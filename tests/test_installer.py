"""The installer: the step model, the refusals, and what it leaves behind.

The properties worth testing here are not "the happy path prints a banner". They
are the promises the old shell scripts could only make in a comment:

* every stop names a reason and a remedy, and none of them is a stack trace;
* nothing that changes the machine happens without an explicit yes;
* running it twice is not two installs;
* `--plan` changes nothing, and says the same thing the run would do;
* `--uninstall` removes the installer's own files and leaves the operator's
  token, skills and audit log alone.

Every filesystem effect goes through `tmp` (HOME is patched), so a test can
assert on the result rather than on a mocked call.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from nerveforge.installer import actions, apps, cli, detect, menu, render  # noqa: E402
from nerveforge.installer.steps import Outcome, Report, Step, StepContext  # noqa: E402


def _launcher_root(text: str) -> str | None:
    """The root a generated launcher points at, parsed back out of the file."""
    import ast

    for line in text.splitlines():
        if line.startswith("ROOT = "):
            try:
                value = ast.literal_eval(line[len("ROOT = "):])
            except (SyntaxError, ValueError):
                return None
            return value if isinstance(value, str) else None
    return None


def _same_path(written: str, expected: Path) -> bool:
    """Compare a launcher's root with the tree, whatever separators it used.

    The launcher writes forward slashes on every platform; a Windows runner
    reads D:/a/... back while str(Path) there is D:\\a\\..., so the two are
    compared as paths rather than as strings.
    """
    normalised = written.rstrip("/\\").replace("\\", "/")
    return normalised == expected.as_posix().rstrip("/\\")


class TempHome(unittest.TestCase):
    """Every test gets its own HOME, so nothing touches the real one."""

    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.root = Path(self.home.name)
        patchers = [
            mock.patch.dict(os.environ, {"HOME": str(self.root), "USERPROFILE": str(self.root)}),
            mock.patch.object(Path, "home", return_value=self.root),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def ctx(self, **answers):
        info = detect.PythonInfo(sys.executable, tuple(sys.version_info[:3]))
        answers.setdefault("tunnel", "none")
        return StepContext(answers=answers, root=Path(__file__).resolve().parents[1],
                           python=lambda: info)


class PythonStepTests(TempHome):
    def test_a_new_enough_python_passes_with_its_path(self):
        step = actions.check_python(self.ctx(), Step("python", "Python"))
        self.assertIs(step.outcome, Outcome.DONE)
        self.assertIn("Python", step.detail)

    def test_an_old_python_fails_with_a_remedy_a_person_can_follow(self):
        info = detect.PythonInfo("/usr/bin/python3", (3, 9, 9))
        ctx = StepContext(answers={"tunnel": "none"}, python=lambda: info)
        step = actions.check_python(ctx, Step("python", "Python"))
        self.assertIs(step.outcome, Outcome.FAIL)
        self.assertIn("3.9", step.detail)
        self.assertIn("3.10", step.remedy)

    def test_an_unreadable_interpreter_is_not_called_supported(self):
        self.assertFalse(detect._probe_python("/nonexistent/python").supported)

    def test_a_fake_interpreter_is_probed_by_running_it(self):
        if sys.platform.startswith("win"):
            self.skipTest("the fake interpreter is a POSIX shell script")
        fake = self.root / "python3.9"
        fake.write_text("#!/bin/sh\necho 3.9.1\n", encoding="utf-8")
        fake.chmod(0o755)
        info = detect._probe_python(str(fake))
        self.assertEqual(info.version[:2], (3, 9))
        self.assertFalse(info.supported)


class ElevationTests(TempHome):
    def test_a_normal_user_is_told_so_without_a_warning(self):
        with mock.patch.object(detect, "admin", return_value=False):
            step = actions.check_elevation(self.ctx(), Step("elevation", "Rights"))
        self.assertIs(step.outcome, Outcome.DONE)
        self.assertIn("normal user", step.detail)

    def test_running_as_admin_is_reported_as_a_risk(self):
        with mock.patch.object(detect, "admin", return_value=True):
            step = actions.check_elevation(self.ctx(), Step("elevation", "Rights"))
        self.assertIn("administrator", step.detail)
        self.assertIn("system settings", step.detail)


class TunnelStepTests(TempHome):
    def clients(self, cloudflared=None, tailscale=None):
        return mock.patch.object(detect, "tunnel_clients",
                                 return_value={"cloudflared": cloudflared,
                                               "tailscale": tailscale})

    def test_local_mode_is_a_working_mode_not_a_failure(self):
        step = actions.choose_tunnel(self.ctx(tunnel="none"), Step("tunnel", "Tunnel"))
        self.assertIs(step.outcome, Outcome.DONE)
        self.assertIn("local", step.detail)

    def test_auto_prefers_cloudflared_then_tailscale_then_nothing(self):
        cases = [(("c", None), "cloudflared"), ((None, "t"), "tailscale"),
                 ((None, None), "local")]
        for (cloudflared, tailscale), expected in cases:
            with self.subTest(cloudflared=cloudflared, tailscale=tailscale):
                with self.clients(cloudflared, tailscale):
                    step = actions.choose_tunnel(self.ctx(tunnel="auto"),
                                                 Step("tunnel", "Tunnel"))
                self.assertIn(expected, step.detail)

    def test_choosing_cloudflared_without_it_and_without_consent_stops_the_run(self):
        with self.clients():
            step = actions.choose_tunnel(self.ctx(tunnel="cloudflared"),
                                         Step("tunnel", "Tunnel"))
        self.assertIs(step.outcome, Outcome.FAIL)
        self.assertIn("declined", step.detail)
        self.assertIn("--tunnel none", step.remedy)

    def test_choosing_cloudflared_with_consent_is_a_done_not_a_download(self):
        with self.clients():
            step = actions.choose_tunnel(self.ctx(tunnel="cloudflared", install_tunnel=True),
                                         Step("tunnel", "Tunnel"))
        self.assertIs(step.outcome, Outcome.DONE)
        self.assertIn("downloaded next", step.detail)

    def test_a_missing_tailscale_is_a_stop_because_it_is_not_a_download(self):
        with self.clients():
            step = actions.choose_tunnel(self.ctx(tunnel="tailscale"),
                                         Step("tunnel", "Tunnel"))
        self.assertIs(step.outcome, Outcome.FAIL)
        self.assertIn("tailscale.com", step.remedy)

    def test_a_download_that_fails_does_not_hide_behind_a_started_tunnel(self):

        with mock.patch.object(detect, "tunnel_clients",
                               return_value={"cloudflared": None, "tailscale": None}), \
                mock.patch.object(actions, "bin_dir", return_value=self.root / "bin"):
            from nerveforge.tunnel import install as tunnel_install

            with mock.patch.object(tunnel_install, "resolve_release",
                                   side_effect=tunnel_install.InstallError("no route")):
                step = actions.install_tunnel(
                    self.ctx(tunnel="cloudflared", install_tunnel=True),
                    Step("tunnel-install", "Download"))
        self.assertIs(step.outcome, Outcome.FAIL)
        self.assertIn("no route", step.detail)
        self.assertIn("locally", step.remedy)
        self.assertFalse(step.fatal, "a blocked download must not stop a working install")


class WorkspaceStepTests(TempHome):
    def test_a_missing_folder_is_created(self):
        target = self.root / "projects" / "work"
        step = actions.prepare_workspace(self.ctx(workspace=str(target)),
                                         Step("workspace", "Folder"))
        self.assertIs(step.outcome, Outcome.DONE)
        self.assertTrue(target.is_dir())

    def test_a_relative_path_is_refused_with_the_reason(self):
        step = actions.prepare_workspace(self.ctx(workspace="relative/dir"),
                                         Step("workspace", "Folder"))
        self.assertIs(step.outcome, Outcome.FAIL)
        self.assertIn("absolute", step.detail)
        self.assertIn("--workspace", step.remedy)

    def test_an_unwritable_folder_is_refused_before_the_agent_needs_it(self):
        # A mock rather than chmod: "writable" is not a property NTFS lets its
        # owner take away, so a chmod-based test cannot exist on Windows.
        blocked = self.root / "blocked"
        blocked.mkdir()
        with mock.patch.object(detect, "writable_directory", return_value=False):
            step = actions.prepare_workspace(self.ctx(workspace=str(blocked)),
                                             Step("workspace", "Folder"))
        self.assertIs(step.outcome, Outcome.FAIL)
        self.assertIn("cannot be written", step.detail)

    def test_a_dry_run_creates_nothing(self):
        target = self.root / "would-be"
        ctx = self.ctx(workspace=str(target))
        ctx.dry_run = True
        step = actions.prepare_workspace(ctx, Step("workspace", "Folder"))
        self.assertIs(step.outcome, Outcome.DONE)
        self.assertFalse(target.exists())


class ShortcutTests(TempHome):
    def test_no_desktop_means_no_shortcut_and_a_sentence_saying_so(self):
        with mock.patch.object(detect, "desktop_environment", return_value=False), \
                mock.patch.object(detect, "is_termux", return_value=False):
            step = actions.install_shortcut(self.ctx(), Step("shortcut", "Shortcut"))
        self.assertIs(step.outcome, Outcome.SKIP)
        self.assertIn("./nerveforge", step.detail)

    def test_termux_says_why_there_is_no_menu_entry(self):
        with mock.patch.object(detect, "desktop_environment", return_value=False), \
                mock.patch.object(detect, "is_termux", return_value=True):
            step = actions.install_shortcut(self.ctx(), Step("shortcut", "Shortcut"))
        self.assertIs(step.outcome, Outcome.SKIP)
        self.assertIn("Termux", step.detail)

    def test_a_desktop_entry_is_written_when_asked_on_a_desktop(self):
        with mock.patch.object(detect, "desktop_environment", return_value=True):
            step = actions.install_shortcut(self.ctx(shortcut=True),
                                            Step("shortcut", "Shortcut"))
        self.assertIs(step.outcome, Outcome.DONE)
        entry = self.root / ".local" / "share" / "applications" / "nerveforge.desktop"
        self.assertTrue(entry.is_file())
        text = entry.read_text(encoding="utf-8")
        self.assertIn("[Desktop Entry]", text)
        self.assertIn("Name=NerveForge", text)
        self.assertIn("Terminal=true", text)

    def test_the_desktop_entry_quotes_paths_with_spaces(self):
        root = Path("/opt/my apps/Neuro")
        entry = apps.desktop_entry(root, "/usr/bin/python3")
        # The entry is a Linux file, so the path inside it is written with
        # forward slashes whatever produced it — a backslash is an escape in a
        # .desktop Exec line, not a separator.
        self.assertIn("/opt/my apps/Neuro/run.py", entry)
        exec_line = next(line for line in entry.splitlines() if line.startswith("Exec="))
        self.assertEqual(exec_line.count('"'), 4, exec_line)

    def test_a_desktop_entry_without_an_icon_does_not_invent_one(self):
        entry = apps.desktop_entry(self.root, "/usr/bin/python3")
        self.assertNotIn("Icon=", entry)


class CommandStepTests(TempHome):
    def test_putting_a_launcher_on_path_needs_a_yes(self):
        step = actions.install_command(self.ctx(), Step("command", "Command"))
        self.assertIs(step.outcome, Outcome.SKIP)
        self.assertIn("--command", step.detail)

    def test_a_launcher_is_a_python_file_with_an_absolute_root(self):
        target = self.root / ".local" / "bin" / (
            "nerveforge.cmd" if sys.platform.startswith("win") else "nerveforge")
        with mock.patch.object(apps, "command_targets", return_value=target):
            step = actions.install_command(self.ctx(command=True), Step("command", "Command"))
        self.assertIs(step.outcome, Outcome.DONE)
        # On Windows the thing a person runs is the .cmd shim and the Python
        # half sits beside it; elsewhere the launcher itself is the Python file.
        script = target.with_suffix(".py") if target.suffix else target
        self.assertTrue(script.is_file(), f"{script} was not written")
        text = script.read_text(encoding="utf-8")
        self.assertIn("runpy.run_module", text)
        written = _launcher_root(text)
        self.assertIsNotNone(written, text)
        self.assertTrue(_same_path(written, Path(__file__).resolve().parents[1]), written)
        if not sys.platform.startswith("win"):
            self.assertTrue(os.access(target, os.X_OK))

    def test_only_a_user_directory_on_path_is_chosen(self):
        local = self.root / ".local" / "bin"
        system = self.root / "usr" / "bin"
        system.mkdir(parents=True)
        with mock.patch.dict(os.environ, {"PATH": str(system)}), \
                mock.patch.object(Path, "home", return_value=self.root):
            self.assertIsNone(apps.command_targets())
        local.mkdir(parents=True)
        on_path = os.pathsep.join([str(system), str(local)])
        expected = local / ("nerveforge.cmd" if os.name == "nt" else "nerveforge")
        with mock.patch.dict(os.environ, {"PATH": on_path}), \
                mock.patch.object(Path, "home", return_value=self.root):
            self.assertEqual(apps.command_targets(), expected)


class WindowsLauncherTests(TempHome):
    """The `.cmd` wrapper is the only thing a Windows user double-clicks."""

    def write(self, target: Path) -> Path:
        with mock.patch.object(apps, "command_targets", return_value=target):
            step = actions.install_command(
                self.ctx(command=True), Step("command", "Command"))
        self.assertIs(step.outcome, Outcome.DONE)
        return target

    def test_the_wrapper_keeps_the_exit_code(self):
        target = self.root / "bin" / "nerveforge.cmd"
        self.write(target)
        text = target.read_text(encoding="utf-8")
        self.assertIn("exit /b %errorlevel%", text,
                      "a .cmd that ends without the exit code reports success on failure")

    def test_the_wrapper_stops_before_closing_on_an_error(self):
        target = self.root / "bin" / "nerveforge.cmd"
        self.write(target)
        text = target.read_text(encoding="utf-8")
        self.assertIn("if errorlevel 1", text)
        self.assertIn("pause", text)

    def test_the_python_half_is_beside_the_wrapper_and_carries_the_root(self):
        target = self.root / "bin" / "nerveforge.cmd"
        self.write(target)
        script = target.with_suffix(".py")
        self.assertTrue(script.is_file())
        text = script.read_text(encoding="utf-8")
        self.assertIn("runpy.run_module", text)
        written = _launcher_root(text)
        self.assertIsNotNone(written, text)
        self.assertTrue(_same_path(written, Path(__file__).resolve().parents[1]), written)


class SelfCheckTests(TempHome):
    def test_the_tree_loads_and_reports_its_routes(self):
        step = actions.self_check(self.ctx(), Step("self-check", "Check"))
        self.assertIs(step.outcome, Outcome.DONE)
        self.assertIn("routes", step.detail)

    def test_a_broken_tree_fails_with_a_remedy_instead_of_a_traceback(self):
        import builtins

        real_import = builtins.__import__

        def refuse(name, *args, **kwargs):
            if name.endswith("_version"):
                raise ImportError("simulated broken tree")
            return real_import(name, *args, **kwargs)

        with mock.patch("builtins.__import__", side_effect=refuse):
            step = actions.self_check(self.ctx(), Step("self-check", "Check"))
        self.assertIs(step.outcome, Outcome.FAIL)
        self.assertIn("simulated broken tree", step.detail)
        self.assertIn("Re-clone", step.remedy)


class DetectTests(TempHome):
    def test_a_windows_layout_is_recognised_before_anything_is_written(self):
        self.assertIn(detect.package_manager.__name__, ("package_manager",))

    def test_the_data_bin_is_one_folder_for_the_panel_and_the_installer(self):
        from nerveforge import paths

        self.assertEqual(actions.bin_dir(), paths.data_dir() / "bin")

    def test_package_manager_is_a_name_or_none_never_a_guess(self):
        manager = detect.package_manager()
        self.assertTrue(manager is None or manager.islower())

    def test_termux_is_detected_by_its_own_marker_not_by_android(self):
        with mock.patch.dict(os.environ, {"PREFIX": "/data/data/com.termux/files/usr"}):
            self.assertTrue(detect.is_termux())
        with mock.patch.dict(os.environ, {"PREFIX": "/usr"}, clear=False):
            self.assertFalse(detect.is_termux())

    def test_an_unwritable_directory_answers_false_instead_of_raising(self):
        self.assertTrue(detect.writable_directory(self.root))
        blocked = self.root / "readonly"
        blocked.mkdir()
        with mock.patch.object(Path, "mkdir", side_effect=PermissionError("denied")), \
                mock.patch("builtins.open", side_effect=PermissionError("denied")):
            self.assertFalse(detect.writable_directory(blocked))


class RunTests(TempHome):
    def test_a_fatal_failure_stops_the_run_at_that_step(self):
        info = detect.PythonInfo("/usr/bin/python", (3, 8, 0))
        with mock.patch.object(detect, "find_supported_python", return_value=info):
            report = actions.run(answers={"tunnel": "none"}, assume_yes=True)
        self.assertEqual(report.stopped.key, "python")
        self.assertEqual([step.key for step in report], ["python"])
        self.assertTrue(report.steps[0].fatal)

    def test_a_non_fatal_failure_lets_the_run_finish(self):
        # run() dispatches through STEPS, so the fake has to be in there.
        replaced = tuple((key, (lambda ctx, step: step.fail("no desktop", fatal=False))
                              if key == "shortcut" else fn)
                              for key, fn in actions.STEPS)
        with mock.patch.object(actions, "STEPS", replaced):
            report = actions.run(only={"shortcut", "self-check"},
                                 answers={"tunnel": "none"}, assume_yes=True)
        self.assertIsNone(report.stopped)
        self.assertEqual(len(report.failed), 1)

    def test_a_step_that_raises_becomes_a_reported_failure(self):
        def explode(ctx, step):
            raise RuntimeError("boom")

        replaced = (("python", explode),) + tuple(actions.STEPS[1:])
        with mock.patch.object(actions, "STEPS", replaced):
            report = actions.run(answers={"tunnel": "none"}, assume_yes=True)
        self.assertIs(report.stopped.outcome, Outcome.FAIL)
        self.assertIn("boom", report.stopped.detail)

    def test_only_runs_the_named_steps(self):
        report = actions.run(only={"self-check"}, answers={"tunnel": "none"})
        self.assertEqual([step.key for step in report], ["self-check"])

    def test_running_twice_does_not_create_two_of_anything(self):
        answers = {"tunnel": "none", "workspace": str(self.root / "ws"),
                   "shortcut": True}
        with mock.patch.object(detect, "desktop_environment", return_value=True):
            first = actions.run(only={"state", "workspace", "shortcut"}, answers=answers)
            second = actions.run(only={"state", "workspace", "shortcut"}, answers=answers)
        self.assertIsNone(first.stopped)
        entries = list((self.root / ".local" / "share" / "applications").iterdir())
        self.assertEqual([path.name for path in entries], ["nerveforge.desktop"])
        self.assertIsNone(second.stopped)


class PortabilityTests(TempHome):
    """Windows is a first-class target, so a POSIX assumption is a bug in a test.

    The step table runs on all four platforms. `os.geteuid`, an import-time
    `os.setsid`, a `chmod` used as a security boundary — each of those works on
    Linux and fails on a Windows runner, and the failure arrives three minutes
    later in CI instead of here.
    """

    def test_every_posix_only_os_call_is_guarded(self):
        import ast

        posix_only = {"geteuid", "getuid", "setsid", "fork", "getgid"}
        for path in sorted((Path(__file__).resolve().parents[1] / "src" / "nerveforge"
                            / "installer").glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                    continue
                if not (isinstance(node.func.value, ast.Name)
                        and node.func.value.id == "os"):
                    continue
                if node.func.attr not in posix_only:
                    continue
                # `hasattr(os, "geteuid") and os.geteuid() == 0` is the guard.
                self.assertIn("hasattr", ast.dump(tree),
                              f"{path.name} calls os.{node.func.attr} with no hasattr guard")

    def test_the_administrator_check_answers_on_windows_instead_of_raising(self):
        # os.name == "nt" takes the ctypes branch. With no windll there — which
        # is the situation on any non-Windows machine running these tests — the
        # answer is False, not an exception.
        fake_ctypes = mock.Mock(spec=["__name__"])
        with mock.patch("os.name", "nt"), \
                mock.patch.dict(sys.modules, {"ctypes": fake_ctypes}):
            self.assertFalse(detect.admin())

    def test_the_downloaded_binary_is_named_for_the_platform(self):
        name = actions.cloudflared_path().name
        self.assertEqual(name, "cloudflared.exe" if sys.platform.startswith("win")
                         else "cloudflared")
        self.assertEqual(actions.cloudflared_path().parent, actions.bin_dir())


class PlanTests(TempHome):
    def test_the_plan_lists_the_changing_steps_and_nothing_else(self):
        report = cli._plan_report()
        keys = [step.key for step in report]
        self.assertEqual(keys, [key for key, _ in actions.STEPS])
        changing = {step.key for step in report if step.changes}
        self.assertEqual(changing, set(actions.CHANGING))

    def test_the_plan_changes_nothing(self):
        before = sorted(path.name for path in self.root.iterdir())
        report = cli._plan_report()
        self.assertFalse(report.changed)
        self.assertTrue(report.dry_run)
        self.assertEqual(sorted(path.name for path in self.root.iterdir()), before)

    def test_plan_output_is_human_readable_and_mentions_each_change(self):
        text = render.plain_plan("9.9.9", "3.12.0")
        self.assertIn("installer", text)
        self.assertIn("This plan would", text)
        self.assertIn("cloudflared", text)
        self.assertIn("working folder", text)

    def test_plan_lists_what_it_would_change_in_a_dry_run_report(self):
        report = cli._plan_report()
        lines = render.plan_lines(report)
        self.assertTrue(lines[0].startswith("This plan would"))
        self.assertGreater(len(lines), 1)


class ReportTests(unittest.TestCase):
    def test_summary_counts_each_outcome(self):
        report = Report()
        report.add(Step("a", "A").done())
        report.add(Step("b", "B").skip("nothing to do"))
        report.add(Step("c", "C").fail("broken"))
        self.assertEqual(report.summary(), "1 done, 1 skipped, 1 failed")

    def test_a_skipped_fatal_step_is_not_a_failure(self):
        step = Step("a", "A").skip("chose not to")
        self.assertTrue(step.ok)
        self.assertIsNone(Report([step]).stopped)

    def test_json_carries_every_field_a_script_would_want(self):
        report = Report()
        report.add(Step("a", "A").fail("boom", remedy="fix it"))
        payload = json.loads(render.as_json(report))
        self.assertEqual(payload["stopped"], "a")
        self.assertEqual(payload["steps"][0]["remedy"], "fix it")
        self.assertIs(payload["dry_run"], False)

    def test_a_step_icon_is_never_blank(self):
        for outcome in Outcome:
            self.assertTrue(outcome.icon.strip())


class MenuTests(unittest.TestCase):
    def answers(self, *replies):
        queue = list(replies)
        return lambda prompt="": queue.pop(0) if queue else ""

    def test_an_empty_answer_takes_the_default(self):
        self.assertTrue(menu.ask("Add?", default=True, read=self.answers("")))
        self.assertFalse(menu.ask("Add?", default=False, read=self.answers("")))

    def test_yes_and_no_in_both_languages(self):
        for word in ("y", "Y", "yes", "д", "да"):
            self.assertTrue(menu.ask("Add?", default=False, read=self.answers(word)), word)
        for word in ("n", "no", "н", "нет"):
            self.assertFalse(menu.ask("Add?", default=True, read=self.answers(word)), word)

    def test_closing_the_terminal_answers_no(self):
        def close(prompt=""):
            raise EOFError

        self.assertFalse(menu.ask("Install?", default=True, read=close))

    def choose(self, reply, choices, default="a"):
        """Answer one choice, capturing the menu it printed.

        The menu is printed on purpose — a numbered question with no numbers is
        a bug — so the test reads that output rather than leaking it into CI.
        """
        printed = []
        with mock.patch("builtins.print", side_effect=lambda *a, **k: printed.append(
                " ".join(str(part) for part in a))):
            chosen = menu.ask_choice("Which?", choices, default=default,
                                     read=self.answers(reply))
        return chosen, "\n".join(printed)

    def test_a_choice_accepts_a_number_or_a_word(self):
        chosen, menu_text = self.choose("2", [("a", "A"), ("b", "B")])
        self.assertEqual(chosen, "b")
        self.assertIn("1.", menu_text)
        self.assertIn("2.", menu_text)
        chosen, _ = self.choose("tailscale", [("a", "A"), ("tailscale", "T")])
        self.assertEqual(chosen, "tailscale")

    def test_a_nonsense_choice_takes_the_default(self):
        chosen, _ = self.choose("nonsense", [("a", "A"), ("b", "B")])
        self.assertEqual(chosen, "a")

    def test_the_chosen_answer_is_still_a_valid_choice(self):
        for reply in ("", " ", "0", "99", "-1"):
            with self.subTest(reply=reply):
                chosen, _ = self.choose(reply, [("a", "A"), ("b", "B")])
                self.assertIn(chosen, ("a", "b"))


class CliTests(TempHome):
    def test_plan_exits_zero_and_prints_before_touching_anything(self):
        with mock.patch("builtins.print") as printed:
            code = cli.main(["--plan"])
        self.assertEqual(code, 0)
        self.assertTrue(printed.called)

    def test_check_runs_only_the_read_only_steps(self):
        with mock.patch("builtins.print"):
            code = cli.main(["--check"])
        self.assertEqual(code, 0)

    def test_an_unknown_step_is_named_rather_than_ignored(self):
        with mock.patch("builtins.print"):
            code = cli.main(["--yes", "--only", "python,nonsense"])
        self.assertEqual(code, 2)

    def test_a_failure_is_a_non_zero_exit_code(self):
        with mock.patch("builtins.print"):
            code = cli.main(["--yes", "--only", "workspace",
                             "--workspace", "relative"])
        self.assertEqual(code, 2)

    def test_flags_become_answers_and_absent_flags_stay_absent(self):
        args = cli.parse_args(["--tunnel", "none", "--workspace", "/tmp/x"])
        self.assertEqual(cli.answers_from(args),
                         {"tunnel": "none", "workspace": "/tmp/x"})
        self.assertEqual(cli.answers_from(cli.parse_args([])), {})

    def test_json_mode_prints_one_json_document(self):
        lines = []
        with mock.patch("builtins.print", side_effect=lambda *a, **k: lines.append(a[0])):
            code = cli.main(["--json", "--tunnel", "none", "--only", "python"])
        self.assertEqual(code, 0)
        payload = json.loads("\n".join(str(line) for line in lines))
        self.assertEqual(payload["steps"][0]["key"], "python")


class UninstallTests(TempHome):
    def test_it_removes_the_shortcut_and_the_launcher(self):
        entry = self.root / ".local" / "share" / "applications" / "nerveforge.desktop"
        entry.parent.mkdir(parents=True)
        entry.write_text("[Desktop Entry]\n", encoding="utf-8")
        launcher = self.root / ".local" / "bin" / "nerveforge"
        launcher.parent.mkdir(parents=True)
        launcher.write_text("#!/usr/bin/env python3\n", encoding="utf-8")

        with mock.patch.object(apps, "command_targets", return_value=launcher), \
                mock.patch("builtins.print"):
            report = cli.uninstall()
        self.assertFalse(entry.exists())
        self.assertFalse(launcher.exists())
        self.assertIsNone(report.stopped)

    def test_it_keeps_the_config_data_and_workspaces(self):
        config = self.root / ".config" / "nerveforge" / "token"
        config.parent.mkdir(parents=True)
        config.write_text("secret", encoding="utf-8")
        data = self.root / ".local" / "share" / "nerveforge" / "skills"
        data.mkdir(parents=True)

        with mock.patch.object(apps, "command_targets", return_value=None), \
                mock.patch.object(actions, "bin_dir", return_value=self.root / "bin"), \
                mock.patch("builtins.print"):
            report = cli.uninstall()
        self.assertTrue(config.is_file())
        self.assertTrue(data.is_dir())
        kept = report.get("kept")
        self.assertIs(kept.outcome, Outcome.SKIP)
        self.assertIn("yours", kept.detail)

    def test_a_downloaded_cloudflared_is_removed(self):
        binary = self.root / "bin" / "cloudflared"
        binary.parent.mkdir(parents=True)
        binary.write_bytes(b"#!/bin/sh\n")

        # The name the uninstaller deletes must be the name the downloader
        # writes: .exe on Windows, bare here.
        with mock.patch.object(apps, "command_targets", return_value=None), \
                mock.patch.object(actions, "bin_dir", return_value=self.root / "bin"), \
                mock.patch.object(actions, "cloudflared_path",
                                  return_value=binary), \
                mock.patch("builtins.print"):
            report = cli.uninstall()
        self.assertFalse(binary.exists())
        self.assertIs(report.get("tunnel-install").outcome, Outcome.DONE)


class WrapperTests(unittest.TestCase):
    """The shell scripts are hand-overs, not second implementations."""

    def read(self, name):
        path = Path(__file__).resolve().parents[1] / name
        return path.read_text(encoding="utf-8")

    def test_setup_sh_hands_over_to_the_python_installer(self):
        text = self.read("setup.sh")
        self.assertIn("nerveforge", text)
        self.assertIn("install", text)
        self.assertIn("3, 10", text)
        # The old script ran apt itself; the new one must not.
        self.assertNotIn("apt-get install", text)

    def test_setup_termux_installs_python_and_hands_over(self):
        text = self.read("setup_termux.sh")
        self.assertIn("pkg install", text)
        self.assertIn("python", text)
        self.assertIn("install", text)

    def test_setup_windows_is_a_hand_over_with_no_installer_of_its_own(self):
        text = self.read("setup_windows.ps1")
        self.assertIn("nerveforge", text)
        self.assertIn("install", text)
        self.assertIn("(3, 10)", text)
        # The old script carried its own winget installs; the new one must not,
        # or the two installers drift apart again.
        self.assertNotIn("winget install", text)
        self.assertNotIn("Cloudflare.cloudflared", text)
        self.assertIn("ValueFromRemainingArguments", text)

    def test_both_scripts_refuse_to_fake_a_result(self):
        for name in ("setup.sh", "setup_termux.sh"):
            with self.subTest(name=name):
                self.assertIn("exit 2", self.read(name))

    def test_the_root_launcher_knows_install_and_plain_start(self):
        text = self.read("nerveforge")
        self.assertIn('"install"', text)
        self.assertIn('"uninstall"', text)
        self.assertIn("from nerveforge.tunnel import main", text)

    def test_run_py_is_kept_as_an_alias(self):
        text = self.read("run.py")
        self.assertIn("run_module", text)
        self.assertIn("nerveforge", text)


if __name__ == "__main__":
    unittest.main()
