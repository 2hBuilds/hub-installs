import contextlib
import csv
import datetime
import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import fetch_installs  # noqa: E402

BOOTSTRAP = {
    "version": "1.12.39",
    "artifacts": [
        {"name": "http-api-1.2.23.jar", "path": "x"},
        {"name": "okhttp-3.14.9.jar", "path": "x"},
        {"name": "client-1.12.39.jar", "path": "x"},
    ],
}


def fake_fetch(feed, bootstrap=BOOTSTRAP):
    seen = []

    def fetch(url):
        seen.append(url)
        if url == fetch_installs.BOOTSTRAP_URL:
            return bootstrap
        return feed

    fetch.seen = seen
    return fetch


def setUpModule():
    global _quiet
    _quiet = contextlib.redirect_stdout(io.StringIO())
    _quiet.__enter__()


def tearDownModule():
    _quiet.__exit__(None, None, None)


class ClientVersionTest(unittest.TestCase):
    def test_reads_the_client_artifact_when_it_is_not_first(self):
        self.assertEqual(fetch_installs.client_version(BOOTSTRAP), "1.12.39")

    def test_prefers_an_explicit_version_field(self):
        bootstrap = {"artifacts": [{"name": "okio-1.17.2.jar"}, {"name": "client-9.9.9.jar", "version": "1.2.3"}]}
        self.assertEqual(fetch_installs.client_version(bootstrap), "1.2.3")

    def test_an_artifact_without_a_name_is_skipped(self):
        bootstrap = {"artifacts": [{"name": None}, {"path": "x"}, "junk", {"name": "client-1.12.39.jar"}]}
        self.assertEqual(fetch_installs.client_version(bootstrap), "1.12.39")

    def test_no_client_artifact_is_an_error(self):
        with self.assertRaises(fetch_installs.FetchError):
            fetch_installs.client_version({"artifacts": [{"name": "okio-1.17.2.jar"}]})

    def test_feed_url_uses_the_picked_version(self):
        with tempfile.TemporaryDirectory() as root:
            write_plugins(root, "a")
            fetch = fake_fetch({"a": 1})
            fetch_installs.run(root, fetch, "2026-09-27")
            self.assertEqual(fetch.seen[1], "https://api.runelite.net/runelite-1.12.39/pluginhub")


def write_plugins(root, *slugs):
    with open(os.path.join(root, "plugins.txt"), "w", encoding="utf-8") as f:
        f.write("# comment\n\n" + "\n".join(slugs) + "\n")


def read_series(root):
    with open(os.path.join(root, "data", "installs.csv"), encoding="utf-8", newline="") as f:
        return list(csv.reader(f))


class TrackedTest(unittest.TestCase):
    def read(self, text, encoding="utf-8"):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "plugins.txt")
            with open(path, "w", encoding=encoding) as f:
                f.write(text)
            return fetch_installs.read_tracked(path)

    def test_a_byte_order_mark_is_not_part_of_the_first_slug(self):
        self.assertEqual(self.read("a\nb\n", encoding="utf-8-sig"), ["a", "b"])

    def test_comments_blanks_inline_notes_and_repeats(self):
        self.assertEqual(self.read("# head\n\na\n  b # mine\na\n#c\n"), ["a", "b"])


class SeriesTest(unittest.TestCase):
    def test_same_day_rerun_replaces_rather_than_duplicates(self):
        with tempfile.TemporaryDirectory() as root:
            write_plugins(root, "a", "b")
            fetch_installs.run(root, fake_fetch({"a": 1, "b": 2}), "2026-09-26")
            fetch_installs.run(root, fake_fetch({"a": 5, "b": 6}), "2026-09-27")
            fetch_installs.run(root, fake_fetch({"a": 7, "b": 8}), "2026-09-27")
            self.assertEqual(read_series(root), [
                ["date", "plugin", "installs"],
                ["2026-09-26", "a", "1"],
                ["2026-09-26", "b", "2"],
                ["2026-09-27", "a", "7"],
                ["2026-09-27", "b", "8"],
            ])

    def test_a_tracked_plugin_missing_from_the_feed_gets_an_empty_field(self):
        with tempfile.TemporaryDirectory() as root:
            write_plugins(root, "a", "gone")
            missing = fetch_installs.run(root, fake_fetch({"a": 3}), "2026-09-27")
            self.assertEqual(missing, ["gone"])
            self.assertIn(["2026-09-27", "gone", ""], read_series(root))

    def test_untracked_plugins_stay_out_of_the_series_but_in_the_day_file(self):
        with tempfile.TemporaryDirectory() as root:
            write_plugins(root, "a")
            fetch_installs.run(root, fake_fetch({"a": 3, "big": 900, "c": 3}), "2026-09-27")
            self.assertEqual(len(read_series(root)), 2)
            with open(os.path.join(root, "data", "all", "2026-09-27.csv"), encoding="utf-8") as f:
                self.assertEqual(f.read(), "plugin,installs\nbig,900\na,3\nc,3\n")


class LatestTest(unittest.TestCase):
    def test_latest_json_holds_date_version_and_every_count(self):
        with tempfile.TemporaryDirectory() as root:
            write_plugins(root, "a")
            fetch_installs.run(root, fake_fetch({"a": 3, "b": 4}), "2026-09-27")
            with open(os.path.join(root, "data", "latest.json"), encoding="utf-8") as f:
                latest = json.load(f)
            self.assertEqual(latest, {"date": "2026-09-27", "version": "1.12.39", "counts": {"a": 3, "b": 4}})


def at(text):
    return datetime.datetime.strptime(text, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc)


def read_hourly(root):
    with open(os.path.join(root, "data", "hourly.csv"), encoding="utf-8", newline="") as f:
        return list(csv.reader(f))


class HourlyTest(unittest.TestCase):
    def test_writes_only_hourly_csv_for_the_tracked_plugins(self):
        with tempfile.TemporaryDirectory() as root:
            write_plugins(root, "a", "gone")
            # the day is recorded already, so the catch-up leaves the daily files alone
            fetch_installs.run(root, fake_fetch({"a": 2}), "2026-10-27")
            before = read_series(root)
            missing = fetch_installs.record_hour(root, fake_fetch({"a": 3, "big": 900}), at("2026-10-27T10:37:12"))
            self.assertEqual(missing, ["gone"])
            self.assertEqual(read_hourly(root), [
                ["time", "plugin", "installs"],
                ["2026-10-27T10:37:12Z", "a", "3"],
                ["2026-10-27T10:37:12Z", "gone", ""],
            ])
            self.assertEqual(read_series(root), before)

    def test_keeps_48_hours_and_drops_older_rows(self):
        with tempfile.TemporaryDirectory() as root:
            write_plugins(root, "a")
            for when, n in (("2026-10-25T10:00:00", 1), ("2026-10-25T11:00:00", 2),
                            ("2026-10-26T11:00:00", 3), ("2026-10-27T11:00:00", 4)):
                fetch_installs.record_hour(root, fake_fetch({"a": n}), at(when))
            self.assertEqual([row[0] for row in read_hourly(root)[1:]],
                             ["2026-10-25T11:00:00Z", "2026-10-26T11:00:00Z", "2026-10-27T11:00:00Z"])

    def test_the_same_second_twice_replaces_rather_than_duplicates(self):
        with tempfile.TemporaryDirectory() as root:
            write_plugins(root, "a")
            fetch_installs.record_hour(root, fake_fetch({"a": 1}), at("2026-10-27T10:00:00"))
            fetch_installs.record_hour(root, fake_fetch({"a": 2}), at("2026-10-27T10:00:00"))
            self.assertEqual(read_hourly(root)[1:], [["2026-10-27T10:00:00Z", "a", "2"]])

    def test_a_bad_feed_leaves_the_file_alone(self):
        with tempfile.TemporaryDirectory() as root:
            write_plugins(root, "a")
            fetch_installs.record_hour(root, fake_fetch({"a": 1}), at("2026-10-27T10:00:00"))
            before = read_hourly(root)
            with self.assertRaises(fetch_installs.FetchError):
                fetch_installs.record_hour(root, fake_fetch({"a": -1}), at("2026-10-27T11:00:00"))
            self.assertEqual(read_hourly(root), before)

    def test_main_hourly_flag_records_the_hour(self):
        # with no daily recording the catch-up adds the day's files too; CatchUpTest covers those
        original = fetch_installs.fetch_json
        fetch_installs.fetch_json = fake_fetch({"a": 5})
        try:
            with tempfile.TemporaryDirectory() as root:
                write_plugins(root, "a")
                self.assertEqual(fetch_installs.main(root, ["--hourly"]), 0)
                self.assertIn("hourly.csv", os.listdir(os.path.join(root, "data")))
                self.assertEqual(read_hourly(root)[1][1:], ["a", "5"])
        finally:
            fetch_installs.fetch_json = original


def latest_date(root):
    with open(os.path.join(root, "data", "latest.json"), encoding="utf-8") as f:
        return json.load(f)["date"]


class CatchUpTest(unittest.TestCase):
    def test_just_after_midnight_with_no_daily_recording_it_records_the_day(self):
        # the Dec 2 2026 case: the only runs that day were an hourly one before noon
        with tempfile.TemporaryDirectory() as root:
            write_plugins(root, "a")
            fetch_installs.run(root, fake_fetch({"a": 2}), "2026-10-28")
            fetch_installs.record_hour(root, fake_fetch({"a": 3}), at("2026-10-29T00:37:00"))
            self.assertEqual(latest_date(root), "2026-10-29")
            self.assertEqual(read_series(root)[1:], [["2026-10-28", "a", "2"], ["2026-10-29", "a", "3"]])

    def test_with_no_daily_recording_it_records_the_day(self):
        with tempfile.TemporaryDirectory() as root:
            write_plugins(root, "a", "gone")
            fetch_installs.record_hour(root, fake_fetch({"a": 3, "big": 900}), at("2026-10-29T12:00:00"))
            self.assertEqual(latest_date(root), "2026-10-29")
            self.assertEqual(read_series(root)[1:], [["2026-10-29", "a", "3"], ["2026-10-29", "gone", ""]])
            self.assertTrue(os.path.exists(os.path.join(root, "data", "all", "2026-10-29.csv")))
            self.assertEqual(read_hourly(root)[1][1:], ["a", "3"])

    def test_a_day_the_daily_job_recorded_is_left_as_it_is(self):
        with tempfile.TemporaryDirectory() as root:
            write_plugins(root, "a")
            fetch_installs.run(root, fake_fetch({"a": 7}), "2026-10-29")
            before = read_series(root)
            fetch_installs.record_hour(root, fake_fetch({"a": 9}), at("2026-10-29T15:37:00"))
            self.assertEqual(read_series(root), before)
            self.assertEqual(read_hourly(root)[1][1:], ["a", "9"])

    def test_yesterdays_recording_does_not_count_for_today(self):
        with tempfile.TemporaryDirectory() as root:
            write_plugins(root, "a")
            fetch_installs.run(root, fake_fetch({"a": 7}), "2026-10-28")
            fetch_installs.record_hour(root, fake_fetch({"a": 9}), at("2026-10-29T13:00:00"))
            self.assertEqual(read_series(root)[1:], [["2026-10-28", "a", "7"], ["2026-10-29", "a", "9"]])
            self.assertEqual(latest_date(root), "2026-10-29")

    def test_a_late_daily_run_replaces_the_caught_up_rows(self):
        with tempfile.TemporaryDirectory() as root:
            write_plugins(root, "a")
            fetch_installs.record_hour(root, fake_fetch({"a": 9}), at("2026-10-29T13:00:00"))
            fetch_installs.run(root, fake_fetch({"a": 11}), "2026-10-29")
            self.assertEqual(read_series(root)[1:], [["2026-10-29", "a", "11"]])

    def test_an_unreadable_latest_json_counts_as_no_recording(self):
        with tempfile.TemporaryDirectory() as root:
            write_plugins(root, "a")
            os.makedirs(os.path.join(root, "data"))
            with open(os.path.join(root, "data", "latest.json"), "w", encoding="utf-8") as f:
                f.write("not json")
            fetch_installs.record_hour(root, fake_fetch({"a": 4}), at("2026-10-29T18:00:00"))
            self.assertEqual(latest_date(root), "2026-10-29")


class FailureTest(unittest.TestCase):
    def test_a_bad_feed_fails_and_leaves_history_alone(self):
        with tempfile.TemporaryDirectory() as root:
            write_plugins(root, "a")
            fetch_installs.run(root, fake_fetch({"a": 1}), "2026-09-26")
            before = read_series(root)
            for bad in ({}, [], {"a": "many"}, {"a": True}, {"a": -1}):
                with self.assertRaises(fetch_installs.FetchError):
                    fetch_installs.run(root, fake_fetch(bad), "2026-09-27")
            self.assertEqual(read_series(root), before)

    def main_with(self, fetch):
        original = fetch_installs.fetch_json
        fetch_installs.fetch_json = fetch
        try:
            with tempfile.TemporaryDirectory() as root:
                write_plugins(root, "a")
                with contextlib.redirect_stderr(io.StringIO()) as err:
                    code = fetch_installs.main(root)
                self.assertFalse(os.path.exists(os.path.join(root, "data")))
            return code, err.getvalue()
        finally:
            fetch_installs.fetch_json = original

    def test_main_exits_non_zero_on_a_fetch_failure(self):
        def broken(url):
            raise fetch_installs.FetchError("no network")

        code, err = self.main_with(broken)
        self.assertEqual(code, 1)
        self.assertIn("error: no network", err)

    def test_main_exits_non_zero_with_one_line_on_an_unforeseen_error(self):
        def odd(url):
            raise KeyError("artifacts")

        code, err = self.main_with(odd)
        self.assertEqual(code, 1)
        self.assertEqual(err, "error: unexpected KeyError: 'artifacts'\n")


if __name__ == "__main__":
    unittest.main()
