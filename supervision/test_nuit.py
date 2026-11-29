"""`manage.py nuit` (sub-step 9.1): the commands it chains are replaced by doubles, nothing real runs."""
import fcntl
import tempfile
from datetime import timedelta
from io import StringIO
from pathlib import Path
from unittest import mock

from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.models import LoginCode
from accounts.testing import make_login_code, make_profile
from supervision import locks, slots
from supervision.models import TaskRun

MONDAY, SATURDAY, SUNDAY = "2026-10-19", "2026-10-17", "2026-10-18"
HOLIDAY = "2026-11-11"  # a Wednesday
SAT_HOLIDAY = "2026-08-15"  # a Saturday, Assumption


class Recorder:
    """Stands for call_command: records (name, args), fails for the names in `failing`."""

    def __init__(self, failing=(), say=None):
        self.calls, self.failing, self.say = [], dict(failing), say or {}

    def __call__(self, name, *args, **kwargs):
        self.calls.append((name, args))
        kwargs["stdout"].write(self.say.get(name, f"{name} fait\n"))
        if name in self.failing:
            raise self.failing[name]

    @property
    def names(self):
        return [name for name, _ in self.calls]


class NuitBase(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        override = override_settings(TASK_LOCK_DIR=Path(directory.name))
        override.enable()
        self.addCleanup(override.disable)

    def nuit(self, slot, *options, recorder=None, **kwargs):
        recorder = recorder or Recorder()
        out = StringIO()
        with mock.patch("supervision.management.commands.nuit.call_command", recorder):
            call_command("nuit", slot, *options, stdout=out, **kwargs)
        return recorder, out.getvalue()


class StepTableTests(NuitBase):
    def names(self, slot, date):
        recorder, _ = self.nuit(slot, "--date", date)
        return recorder.names

    def test_business_monday(self):
        self.assertEqual(self.names("nuit", MONDAY), ["collecte", "collecte_wttj", "collecte_ciblee",
                                                      "notation", "purge_offres", "purge_login_codes",
                                                      "purge_journal", "purge_assistant", "clearsessions",
                                                      "purge_taskruns"])

    def test_saturday_runs_the_targeted_pass_alone_and_adds_the_learned_summary(self):
        self.assertEqual(self.names("nuit", SATURDAY), ["collecte_ciblee", "purge_offres", "purge_login_codes",
                                                        "purge_journal", "purge_assistant", "clearsessions",
                                                        "purge_taskruns", "synthese_apprise"])
        run = TaskRun.objects.get()
        states = {s["name"]: s["status"] for s in run.steps}
        self.assertEqual((states["collecte"], states["collecte_wttj"], states["notation"]),
                         ("skipped", "skipped", "skipped"))
        self.assertEqual(states["collecte_ciblee"], "ok")

    def test_sunday_runs_the_targeted_pass_alone(self):
        names = self.names("nuit", SUNDAY)
        self.assertEqual(names[0], "collecte_ciblee")
        self.assertNotIn("collecte", names)
        self.assertNotIn("collecte_wttj", names)
        self.assertNotIn("notation", names)

    def test_sunday_has_no_summary_step_at_all(self):
        self.names("nuit", SUNDAY)
        self.assertNotIn("synthese_apprise", [s["name"] for s in TaskRun.objects.get().steps])

    def test_holiday_is_a_weekend_for_the_collection(self):
        names = self.names("nuit", HOLIDAY)
        self.assertEqual(names[:2], ["collecte_ciblee", "purge_offres"])

    def test_saturday_holiday(self):
        names = self.names("nuit", SAT_HOLIDAY)
        self.assertNotIn("collecte", names)
        self.assertIn("synthese_apprise", names)

    def test_morning_sends_on_a_business_day_only(self):
        self.assertEqual(self.names("matin", MONDAY), ["envoi"])
        self.assertEqual(self.names("matin", SUNDAY), [])
        self.assertEqual(TaskRun.objects.get(day=SUNDAY).steps[0]["status"], "skipped")

    def test_evening_runs_every_day(self):
        self.assertEqual(self.names("soir", SUNDAY), ["relance_onboarding"])

    def test_every_step_is_a_command(self):
        from django.core.management import get_commands
        known = get_commands()
        for steps in slots.SLOTS.values():
            for step in steps:
                self.assertIn(step.name, known)


class CollectionBudgetTests(NuitBase):
    """The night is killed at 2 h 50: the collections share the time that leaves 40 minutes to the scoring and the
    purges (review of lot A). Each gets a deadline; one that has under 5 minutes left is skipped, and says so."""

    class Clock:
        def __init__(self):
            self.now = 1000.0

        def __call__(self):
            return self.now

    def recorder(self, spend=None):
        clock, spend = self.clock, spend or {}

        class Timed(Recorder):
            def __call__(this, name, *args, **kwargs):
                this.deadlines = getattr(this, "deadlines", {})
                this.deadlines[name] = kwargs.get("deadline", "none")
                clock.now += spend.get(name, 0)
                return super().__call__(name, *args, **kwargs)

        return Timed()

    def night(self, *args, spend=None, **kwargs):
        self.clock = self.Clock()
        recorder = self.recorder(spend)
        with mock.patch("supervision.management.commands.nuit.clock", self.clock):
            result = super().nuit("nuit", *args, recorder=recorder, **kwargs)
        return recorder, result

    def steps(self):
        return {step["name"]: step for step in TaskRun.objects.get().steps}

    def test_the_budget_is_the_window_less_forty_minutes(self):
        self.assertEqual(slots.RESERVE, timedelta(minutes=40))
        self.assertEqual(slots.collection_budget("nuit"), timedelta(hours=2, minutes=10))

    def test_each_collection_gets_the_same_deadline_and_the_others_none(self):
        recorder, _ = self.night("--date", MONDAY)
        deadline = 1000.0 + 7800
        for name in ("collecte", "collecte_wttj", "collecte_ciblee"):
            self.assertEqual(recorder.deadlines[name], deadline)
        self.assertEqual(recorder.deadlines["notation"], "none")
        self.assertEqual(recorder.deadlines["purge_offres"], "none")

    def test_the_other_slots_have_no_deadline(self):
        self.clock = self.Clock()
        recorder = self.recorder()
        with mock.patch("supervision.management.commands.nuit.clock", self.clock):
            NuitBase.nuit(self, "matin", "--date", MONDAY, recorder=recorder)
        self.assertEqual(recorder.deadlines["envoi"], "none")

    def test_a_collection_with_under_five_minutes_left_is_skipped_and_says_so(self):
        recorder, (_, out) = self.night("--date", MONDAY, spend={"collecte": 7800 - 299})
        self.assertEqual(recorder.names, ["collecte", "notation", "purge_offres", "purge_login_codes",
                                          "purge_journal", "purge_assistant", "clearsessions", "purge_taskruns"])
        steps = self.steps()
        for name in ("collecte_wttj", "collecte_ciblee"):
            self.assertEqual(steps[name]["status"], "skipped")
            self.assertEqual(steps[name]["cause"], "time")  # what the alert reads: a day off has no cause
            self.assertIn("moins de 5 minutes", steps[name]["output"])
        self.assertIn("moins de 5 minutes", out)
        self.assertEqual(steps["notation"]["status"], "ok")
        self.assertEqual(TaskRun.objects.get().status, "ok")  # a skipped step is not a failure
        self.assertNotIn("cause", steps["collecte"])

    def test_five_minutes_left_still_runs(self):
        recorder, _ = self.night("--date", MONDAY, spend={"collecte": 7800 - 300})
        self.assertIn("collecte_wttj", recorder.names)

    def test_the_skip_is_checked_for_each_collection(self):
        recorder, _ = self.night("--date", MONDAY, spend={"collecte": 3000, "collecte_wttj": 4600})
        self.assertIn("collecte_wttj", recorder.names)
        self.assertNotIn("collecte_ciblee", recorder.names)

    def test_a_dry_run_skips_the_collections_anyway(self):
        recorder, _ = self.night("--date", MONDAY, "--dry-run")
        self.assertNotIn("collecte", recorder.names)

    def test_the_worst_case_leaves_forty_minutes(self):
        """Collections at their own caps (5400 + 5400 + 1800 s) never run past the deadline."""
        from django.conf import settings
        total = settings.SCRAPER_TIMEOUT_S * 2 + settings.SCRAPER_TARGETED_TIMEOUT_S
        self.assertGreater(total, slots.collection_budget("nuit").total_seconds())  # why the deadline exists
        self.assertEqual(settings.SCRAPER_TARGETED_TIMEOUT_S, 1800)


class CollectionReportTests(NuitBase):
    """What the TaskRun keeps of the collection steps (plan of 29/11, point 1): their masked report, the peak memory
    and the figures by source."""

    LINE = {"seconds": 12.5, "pushed": 300, "already_seen": 4, "filtered": 9, "cap_reached": True}

    def recorder(self, say=None, runs=None):
        runs = [{"status": "SUCCEEDED", "seconds": 60.0, "peak_mb": 1500, "sources": {"hellowork": self.LINE}},
                {"status": "SUCCEEDED", "seconds": 30.0, "peak_mb": 900,
                 "sources": {"codeur": {**self.LINE, "cap_reached": False}}}] if runs is None else runs

        class Reporting(Recorder):
            def __call__(this, name, *args, **kwargs):
                if name in ("collecte", "collecte_ciblee"):
                    kwargs["metrics"].extend(runs if name == "collecte" else runs[:1])
                return super().__call__(name, *args, **kwargs)

        return Reporting(say=say)

    def steps(self):
        return {step["name"]: step for step in TaskRun.objects.get().steps}

    def test_the_report_the_peak_and_the_sources_are_kept(self):
        self.nuit("nuit", "--date", MONDAY, recorder=self.recorder(say={"collecte": "Collecte\n1. Run\n"}))
        step = self.steps()["collecte"]
        self.assertEqual(step["output"], "Collecte\n1. Run\n")
        self.assertEqual(step["peak_mb"], 1500)
        self.assertEqual(step["sources"]["hellowork"], self.LINE)
        self.assertFalse(step["sources"]["codeur"]["cap_reached"])

    def test_the_targeted_pass_is_kept_too_and_the_other_steps_stay_short(self):
        self.nuit("nuit", "--date", MONDAY, recorder=self.recorder())
        steps = self.steps()
        self.assertEqual(steps["collecte_ciblee"]["peak_mb"], 1500)
        self.assertIn("collecte_wttj", steps)
        self.assertEqual(set(steps["collecte_wttj"]), {"name", "status", "seconds", "error", "output", "peak_mb",
                                                       "sources"})
        self.assertEqual(set(steps["notation"]), {"name", "status", "seconds", "error"})

    def test_a_step_without_figures_keeps_its_report_and_no_peak(self):
        self.nuit("nuit", "--date", MONDAY, recorder=self.recorder(runs=[]))
        step = self.steps()["collecte"]
        self.assertEqual((step["peak_mb"], step["sources"]), (None, {}))

    def test_the_report_is_masked_and_cut(self):
        say = {"collecte": "proxy http://utilisateur:secret@proxy.example:8080 refusé\n" + "x" * 30_000}
        self.nuit("nuit", "--date", MONDAY, recorder=self.recorder(say=say))
        output = self.steps()["collecte"]["output"]
        self.assertNotIn("secret@", output)
        self.assertLessEqual(len(output), 20_000)

    def test_a_failed_collection_keeps_its_report_too(self):
        recorder = self.recorder(say={"collecte": "Collecte incomplète\n"})
        recorder.failing = {"collecte": CommandError("l’actor a fini en FAILED")}
        with self.assertRaises(CommandError):
            self.nuit("nuit", "--date", MONDAY, recorder=recorder)
        step = self.steps()["collecte"]
        self.assertEqual((step["status"], step["output"]), ("failed", "Collecte incomplète\n"))

    def test_the_nuit_gives_no_sink_to_the_other_steps(self):
        seen = {}

        class Spy(Recorder):
            def __call__(self, name, *args, **kwargs):
                seen[name] = "metrics" in kwargs
                return super().__call__(name, *args, **kwargs)

        self.nuit("nuit", "--date", MONDAY, recorder=Spy())
        self.assertTrue(seen["collecte_ciblee"])
        self.assertFalse(seen["notation"])

    def test_the_tableau_does_not_show_the_report(self):
        from supervision import dashboard
        self.nuit("nuit", "--date", MONDAY, recorder=self.recorder(say={"collecte": "secret fictif\n"}))
        self.assertNotIn("secret fictif", str(dashboard._runs()))


class JournalTests(NuitBase):
    def test_night_goes_on_when_the_actor_is_not_installed(self):
        real_call_command = call_command

        def call(name, *args, **kwargs):
            if name == "collecte":
                return real_call_command(name, *args, **kwargs)
            kwargs["stdout"].write(f"{name} fait\n")

        with override_settings(SCRAPER_DIR=Path("/nonexistent/actor")), \
                mock.patch("supervision.management.commands.nuit.call_command", call), \
                self.assertRaises(CommandError):
            call_command("nuit", "nuit", "--date", MONDAY, stdout=StringIO())
        run = TaskRun.objects.get()
        states = {step["name"]: step for step in run.steps}
        self.assertEqual(run.status, "failed")
        self.assertEqual(states["collecte"]["status"], "failed")
        self.assertIn("n’est pas installé", states["collecte"]["error"])
        self.assertEqual([name for name, step in states.items() if step["status"] == "ok"],
                         ["collecte_wttj", "collecte_ciblee", "notation", "purge_offres", "purge_login_codes", "purge_journal",
                          "purge_assistant", "clearsessions", "purge_taskruns"])

    def test_failure_does_not_stop_the_next_steps(self):
        recorder = Recorder(failing={"notation": CommandError("Notation incomplète (1 en échec)")})
        with self.assertRaises(CommandError):
            self.nuit("nuit", "--date", MONDAY, recorder=recorder)
        self.assertEqual(recorder.names[-1], "purge_taskruns")
        run = TaskRun.objects.get()
        self.assertEqual(run.status, "failed")
        self.assertIsNotNone(run.finished_at)
        states = {s["name"]: s for s in run.steps}
        self.assertEqual(states["notation"]["status"], "failed")
        self.assertEqual(states["notation"]["error"], "CommandError: Notation incomplète (1 en échec)")
        self.assertEqual(states["purge_offres"]["status"], "ok")

    def test_success_is_recorded_with_steps_and_durations(self):
        _, out = self.nuit("soir", "--date", MONDAY)
        run = TaskRun.objects.get()
        self.assertEqual((run.slot, str(run.day), run.status, run.forced), ("soir", MONDAY, "ok", False))
        self.assertEqual(run.steps[0]["name"], "relance_onboarding")
        self.assertIsInstance(run.steps[0]["seconds"], float)
        self.assertIn("== relance_onboarding ==", out)
        self.assertIn("relance_onboarding fait", out)
        self.assertIn("Résumé", out.splitlines()[-1])

    def test_error_is_cut_to_one_short_line_without_trace(self):
        boom = ValueError("première ligne\nTraceback (most recent call last):\n  File x" + "y" * 500)
        with self.assertRaises(CommandError):
            self.nuit("soir", "--date", MONDAY, recorder=Recorder(failing={"relance_onboarding": boom}))
        error = TaskRun.objects.get().steps[0]["error"]
        self.assertEqual(error, "ValueError: première ligne")
        long = ValueError("mot " * 400)
        with self.assertRaises(CommandError):
            self.nuit("soir", "--date", SUNDAY, recorder=Recorder(failing={"relance_onboarding": long}))
        self.assertEqual(len(TaskRun.objects.get(day=SUNDAY).steps[0]["error"]), 300)

    def test_hooks_are_called_with_outputs(self):
        with mock.patch("supervision.management.commands.nuit.monitor") as monitor:
            self.nuit("soir", "--date", MONDAY)
        run = TaskRun.objects.get()
        monitor.started.assert_called_once_with(run)
        monitor.finished.assert_called_once_with(run, {"relance_onboarding": "relance_onboarding fait\n"})

    def test_no_address_in_the_output(self):
        make_profile("repere-secret@example.fr")
        make_login_code("repere-secret@example.fr", ago=timedelta(days=30).total_seconds())
        out = StringIO()
        for slot in ("soir", "matin", "nuit"):
            with mock.patch("supervision.management.commands.nuit.call_command",
                            self._real_without_actor):
                call_command("nuit", slot, "--dry-run", "--date", MONDAY, stdout=out)
        self.assertNotIn("repere-secret", out.getvalue())

    @staticmethod
    def _real_without_actor(name, *args, **kwargs):
        if name in ("collecte", "notation", "synthese_apprise"):
            return  # the actor and the engine never run in tests
        return call_command(name, *args, **kwargs)


class DryRunTests(NuitBase):
    def test_dry_run_passes_dry_run_and_writes_nothing(self):
        recorder, _ = self.nuit("nuit", "--dry-run", "--date", MONDAY)
        # collecte is skipped: its --dry-run still runs the actor, which marks the offers as seen
        self.assertEqual(recorder.names, ["notation", "purge_offres", "purge_login_codes", "purge_journal",
                                          "purge_assistant"])
        for _, args in recorder.calls:
            self.assertEqual(args, ("--dry-run",))
        self.assertFalse(TaskRun.objects.exists())

    def test_dry_run_of_other_slots(self):
        recorder, _ = self.nuit("matin", "--dry-run", "--date", MONDAY)
        self.assertEqual(recorder.calls, [("envoi", ("--dry-run", f"--date={MONDAY}"))])
        recorder, _ = self.nuit("soir", "--dry-run", "--date", MONDAY)
        self.assertEqual(recorder.calls, [("relance_onboarding", ("--dry-run",))])

    def test_date_reaches_envoi_only_when_given(self):
        recorder, _ = self.nuit("matin", "--date", MONDAY)
        self.assertEqual(recorder.calls, [("envoi", (f"--date={MONDAY}",))])
        recorder, _ = self.nuit("matin", "--force")
        self.assertIn(recorder.calls, ([("envoi", ())], []))

    def test_dry_run_deletes_no_login_code(self):
        make_login_code("a@example.fr", ago=timedelta(days=30).total_seconds())
        call_command("purge_login_codes", "--dry-run", stdout=StringIO())
        self.assertEqual(LoginCode.objects.count(), 1)

    def test_dry_run_runs_even_when_the_slot_is_done(self):
        self.nuit("soir", "--date", MONDAY)
        recorder, _ = self.nuit("soir", "--dry-run", "--date", MONDAY)
        self.assertEqual(recorder.names, ["relance_onboarding"])


class LockTests(NuitBase):
    def test_lock_held_elsewhere(self):
        with open(locks._path("soir"), "a") as other:
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertTrue(locks.is_locked("soir"))
            self.assertFalse(locks.is_locked("matin"))
            recorder = Recorder()
            with self.assertRaisesMessage(CommandError, "Créneau soir déjà en cours."):
                self.nuit("soir", "--date", MONDAY, recorder=recorder)
        self.assertEqual(recorder.calls, [])
        self.assertFalse(TaskRun.objects.exists())
        self.assertFalse(locks.is_locked("soir"))

    def test_lock_is_released_after_a_run(self):
        self.nuit("soir", "--date", MONDAY)
        self.assertFalse(locks.is_locked("soir"))

    def test_lock_dir_is_created(self):
        with tempfile.TemporaryDirectory() as parent, override_settings(TASK_LOCK_DIR=Path(parent) / "locks"):
            self.assertFalse(locks.is_locked("nuit"))
            self.assertTrue((Path(parent) / "locks").is_dir())

    def test_orphan_running_line_is_closed_as_interrupted(self):
        orphan = TaskRun.objects.create(slot="soir", day=SATURDAY, started_at=timezone.now(), status="running")
        other = TaskRun.objects.create(slot="matin", day=SATURDAY, started_at=timezone.now(), status="running")
        self.nuit("soir", "--date", MONDAY)
        orphan.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(orphan.status, "interrupted")
        self.assertIsNotNone(orphan.finished_at)
        self.assertEqual(other.status, "running")


class AlreadyDoneTests(NuitBase):
    def test_second_run_the_same_day_does_nothing(self):
        self.nuit("soir", "--date", MONDAY)
        recorder, out = self.nuit("soir", "--date", MONDAY)
        self.assertEqual(recorder.calls, [])
        self.assertIn("déjà fait", out)
        self.assertEqual(TaskRun.objects.count(), 1)

    def test_a_failed_slot_counts_as_done(self):
        with self.assertRaises(CommandError):
            self.nuit("soir", "--date", MONDAY, recorder=Recorder(failing={"relance_onboarding": ValueError("x")}))
        recorder, _ = self.nuit("soir", "--date", MONDAY)
        self.assertEqual(recorder.calls, [])

    def test_an_interrupted_slot_is_not_done(self):
        TaskRun.objects.create(slot="soir", day=MONDAY, started_at=timezone.now(), status="interrupted")
        recorder, _ = self.nuit("soir", "--date", MONDAY)
        self.assertEqual(recorder.names, ["relance_onboarding"])

    def test_another_day_or_slot_is_not_done(self):
        self.nuit("soir", "--date", MONDAY)
        self.assertEqual(self.nuit("soir", "--date", SUNDAY)[0].names, ["relance_onboarding"])
        self.assertEqual(self.nuit("matin", "--date", MONDAY)[0].names, ["envoi"])

    def test_force_replays_and_marks_the_line(self):
        self.nuit("soir", "--date", MONDAY)
        recorder, _ = self.nuit("soir", "--date", MONDAY, "--force")
        self.assertEqual(recorder.names, ["relance_onboarding"])
        self.assertEqual(list(TaskRun.objects.order_by("id").values_list("forced", flat=True)), [False, True])


class PurgeTaskRunsTests(TestCase):
    def test_runs_older_than_90_days_are_deleted(self):
        now = timezone.now()
        old = TaskRun.objects.create(slot="soir", day=now.date(), started_at=now - timedelta(days=91), status="ok")
        recent = TaskRun.objects.create(slot="soir", day=now.date(), started_at=now - timedelta(days=89), status="ok")
        call_command("purge_taskruns", stdout=StringIO())
        self.assertEqual(list(TaskRun.objects.all()), [recent])
        self.assertFalse(TaskRun.objects.filter(pk=old.pk).exists())
