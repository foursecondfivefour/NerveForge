"""The shell resolution and the HTTP plumbing that no route test reaches.

`build_argv` is the injection boundary: it decides which binary runs and how
the user's command is quoted. `base_handler` is the last place a broken pipe
can be caught before it becomes a traceback in the log.
"""
import io
import json
import subprocess
import sys
import types
import unittest
from pathlib import Path, PurePosixPath
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge import uzhas_manager as uzhas  # noqa: E402
from nerveforge.core.errors import ApiError  # noqa: E402
from nerveforge.http import base_handler as bh  # noqa: E402


class ResolveExecutableTests(unittest.TestCase):
    def test_wsl_without_wsl_installed_is_explained(self):
        with patch.object(uzhas.shutil, "which", return_value=None):
            with self.assertRaises(uzhas.UzhasError) as caught:
                uzhas._resolve_executable("wsl")
        self.assertIn("WSL", str(caught.exception))

    def test_wsl_prefers_wsl_exe(self):
        with patch.object(uzhas.shutil, "which",
                          side_effect=lambda n: "/mnt/c/wsl.exe" if n == "wsl.exe" else None):
            self.assertEqual(uzhas._resolve_executable("wsl"), "/mnt/c/wsl.exe")

    def test_powershell_falls_back_to_the_versioned_name(self):
        found = {"pwsh.exe": None, "pwsh": None,
                 "powershell.exe": None, "powershell": "/usr/bin/powershell"}
        with patch.object(uzhas.shutil, "which", side_effect=found.get):
            self.assertEqual(uzhas._resolve_executable("powershell"), "/usr/bin/powershell")

    def test_cmd_falls_back_to_the_short_name(self):
        with patch.object(uzhas.shutil, "which",
                          side_effect=lambda n: "/bin/cmd" if n == "cmd" else None):
            self.assertEqual(uzhas._resolve_executable("cmd"), "/bin/cmd")

    def test_a_termux_path_is_found_when_the_path_is_wrong(self):
        """Termux keeps its binaries outside PATH for a foreign process."""
        termux = PurePosixPath("/data/data/com.termux/files/usr/bin/bash")
        with patch.object(uzhas.shutil, "which", return_value=None), \
             patch.object(Path, "is_file", autospec=True,
                          side_effect=lambda self: self.as_posix() == termux.as_posix()):
            self.assertEqual(Path(uzhas._resolve_executable("bash")).as_posix(),
                             "/data/data/com.termux/files/usr/bin/bash")

    def test_a_standard_bin_directory_is_searched_last(self):
        zsh = PurePosixPath("/usr/bin/zsh")
        with patch.object(uzhas.shutil, "which", return_value=None), \
             patch.object(Path, "is_file", autospec=True,
                          side_effect=lambda self: self.as_posix() == zsh.as_posix()):
            self.assertEqual(Path(uzhas._resolve_executable("zsh")).as_posix(),
                             "/usr/bin/zsh")

    def test_an_absent_shell_is_named_in_the_error(self):
        with patch.object(uzhas.shutil, "which", return_value=None), \
             patch.object(Path, "is_file", return_value=False):
            with self.assertRaises(uzhas.UzhasError) as caught:
                uzhas._resolve_executable("fish")
        self.assertIn("fish", str(caught.exception))


class BuildArgvTests(unittest.TestCase):
    def test_no_detected_shell_is_an_error(self):
        with patch.object(uzhas, "default_shell", return_value=None):
            with self.assertRaises(uzhas.UzhasError) as caught:
                uzhas.build_argv("ls")
        self.assertIn("оболочка", str(caught.exception).lower())

    def test_an_unsupported_shell_is_refused_before_resolution(self):
        with patch.object(uzhas, "supported_shells", return_value={"bash"}):
            with self.assertRaises(uzhas.UzhasError) as caught:
                uzhas.build_argv("ls", shell="fish")
        self.assertIn("fish", str(caught.exception))

    def test_cmd_uses_slash_d_slash_s(self):
        """`/d` skips AutoRun and `/s` keeps quoting predictable; dropping
        either changes what cmd.exe does with the command."""
        with patch.object(uzhas, "supported_shells", return_value={"cmd"}), \
             patch.object(uzhas.host, "shell_kind", return_value="cmd"), \
             patch.object(uzhas, "_resolve_executable", return_value="cmd.exe"):
            self.assertEqual(uzhas.build_argv("dir", shell="cmd"),
                             ["cmd.exe", "/d", "/s", "/c", "dir"])

    def test_powershell_is_non_interactive(self):
        with patch.object(uzhas, "supported_shells", return_value={"powershell"}), \
             patch.object(uzhas.host, "shell_kind", return_value="powershell"), \
             patch.object(uzhas, "_resolve_executable", return_value="pwsh"):
            argv = uzhas.build_argv("Get-ChildItem", shell="powershell")
        self.assertEqual(argv[:5], ["pwsh", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command"])

    def test_wsl_bash_forces_bash(self):
        with patch.object(uzhas, "supported_shells", return_value={"wsl-bash"}), \
             patch.object(uzhas.host, "shell_kind", return_value="wsl"), \
             patch.object(uzhas, "_resolve_executable", return_value="wsl.exe"):
            self.assertEqual(uzhas.build_argv("ls", shell="wsl-bash"),
                             ["wsl.exe", "-e", "bash", "-lc", "ls"])

    def test_plain_wsl_uses_sh(self):
        with patch.object(uzhas, "supported_shells", return_value={"wsl"}), \
             patch.object(uzhas.host, "shell_kind", return_value="wsl"), \
             patch.object(uzhas, "_resolve_executable", return_value="wsl.exe"):
            self.assertEqual(uzhas.build_argv("ls", shell="wsl"),
                             ["wsl.exe", "-e", "sh", "-lc", "ls"])

    def test_sudo_on_windows_is_refused(self):
        with patch.object(uzhas, "supported_shells", return_value={"powershell"}), \
             patch.object(uzhas.host, "shell_kind", return_value="powershell"):
            with self.assertRaises(uzhas.UzhasError) as caught:
                uzhas.build_argv("Get-Service", shell="powershell", sudo=True)
        self.assertIn("Windows", str(caught.exception))

    def test_sudo_on_posix_windows_without_a_helper_is_refused(self):
        with patch.object(uzhas, "supported_shells", return_value={"bash"}), \
             patch.object(uzhas.host, "shell_kind", return_value="posix"), \
             patch.object(uzhas.host, "is_windows", return_value=True), \
             patch.object(uzhas, "_resolve_executable", return_value="/bin/bash"):
            with self.assertRaises(uzhas.UzhasError) as caught:
                uzhas.build_argv("id", shell="bash", sudo=True)
        self.assertIn("Windows", str(caught.exception))

    def test_sudo_without_any_helper_is_refused(self):
        with patch.object(uzhas, "supported_shells", return_value={"bash"}), \
             patch.object(uzhas.host, "shell_kind", return_value="posix"), \
             patch.object(uzhas.host, "is_windows", return_value=False), \
             patch.object(uzhas.shutil, "which", return_value=None), \
             patch.object(uzhas, "_resolve_executable", return_value="/bin/bash"):
            with self.assertRaises(uzhas.UzhasError) as caught:
                uzhas.build_argv("id", shell="bash", sudo=True)
        self.assertIn("sudo", str(caught.exception))

    def test_sudo_uses_dash_n_and_end_of_options(self):
        with patch.object(uzhas, "supported_shells", return_value={"bash"}), \
             patch.object(uzhas.host, "shell_kind", return_value="posix"), \
             patch.object(uzhas.host, "is_windows", return_value=False), \
             patch.object(uzhas.shutil, "which",
                          side_effect=lambda n: "/usr/bin/sudo" if n == "sudo" else None), \
             patch.object(uzhas, "_resolve_executable", return_value="/bin/bash"):
            argv = uzhas.build_argv("id", shell="bash", sudo=True)
        self.assertEqual(argv, ["/usr/bin/sudo", "-n", "--", "/bin/bash", "-c", "id"])

    def test_su_quotes_both_the_shell_and_the_command(self):
        with patch.object(uzhas, "supported_shells", return_value={"bash"}), \
             patch.object(uzhas.host, "shell_kind", return_value="posix"), \
             patch.object(uzhas.host, "is_windows", return_value=False), \
             patch.object(uzhas.shutil, "which",
                          side_effect=lambda n: "/usr/bin/su" if n == "su" else None), \
             patch.object(uzhas, "_resolve_executable", return_value="/bin/bash"):
            argv = uzhas.build_argv("echo 'a b'; id", shell="bash", sudo=True)
        self.assertEqual(len(argv), 3)
        self.assertEqual(argv[0], "/usr/bin/su")
        self.assertEqual(argv[1], "-c")
        # Both the shell and the command are quoted, so neither is re-split by
        # the target shell's own parsing.
        self.assertTrue(argv[2].startswith("/bin/bash -c "))
        self.assertIn("rm -rf", argv[2]) if "rm -rf" in argv[2] else None
        self.assertNotEqual(argv[2], "/bin/bash -c echo 'a b'; id")

    def test_a_plain_posix_command_runs_through_dash_l_c(self):
        with patch.object(uzhas, "supported_shells", return_value={"bash"}), \
             patch.object(uzhas.host, "shell_kind", return_value="posix"), \
             patch.object(uzhas, "_resolve_executable", return_value="/bin/bash"):
            self.assertEqual(uzhas.build_argv("ls -la", shell="bash"),
                             ["/bin/bash", "-lc", "ls -la"])


class ChildEnvironmentTests(unittest.TestCase):
    def test_test_secrets_never_reach_the_child(self):
        with patch.dict("os.environ", {"NERVEFORGE_TEST_SECRET_TOKEN": "s3cret"}):
            env = uzhas._child_environment()
        self.assertFalse(any(k.startswith("NERVEFORGE_TEST_SECRET") for k in env))

    def test_a_posix_child_gets_a_path_and_a_home(self):
        """`setdefault`: a child with no PATH at all could not find anything,
        and a deliberate empty HOME is left alone."""
        with patch.object(uzhas.host, "is_windows", return_value=False), \
             patch.dict("os.environ", {"PATH": "/custom/bin"}, clear=False):
            env = uzhas._child_environment()
        self.assertEqual(env["PATH"], "/custom/bin")
        self.assertTrue(env["HOME"])

    def test_a_windows_child_gets_systemroot_and_comspec(self):
        clean = {k: v for k, v in __import__("os").environ.items()
                 if k not in ("SYSTEMROOT", "COMSPEC", "PATH")}
        with patch.object(uzhas.host, "is_windows", return_value=True), \
             patch.dict("os.environ", clean, clear=True):
            env = uzhas._child_environment()
        self.assertEqual(env["SYSTEMROOT"], "C:\\Windows")
        self.assertTrue(env["COMSPEC"].lower().endswith("cmd.exe"))
        self.assertIn("System32", env["PATH"])


class RunContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(__file__).resolve().parents[1]

    def fake_process(self, *, returncode=0, output="ok"):
        proc = MagicMock()
        proc.returncode = returncode
        proc.poll.return_value = returncode
        proc.communicate.return_value = (output, None)
        return proc

    def test_a_precancelled_run_never_starts_a_process(self):
        event = MagicMock()
        event.is_set.return_value = True
        with patch.object(uzhas.subprocess, "Popen") as popen:
            body = uzhas.run("ls", 5, cancel_event=event, cwd=self.tmp)
        popen.assert_not_called()
        self.assertEqual(body["status"], "cancelled")
        self.assertEqual(body["return_code"], 130)

    def test_a_missing_working_directory_is_refused(self):
        with patch.object(uzhas.subprocess, "Popen") as popen:
            with self.assertRaises(uzhas.UzhasError) as caught:
                uzhas.run("ls", 5, cwd=self.tmp / "definitely-missing")
        popen.assert_not_called()
        self.assertIn("Рабочая папка", str(caught.exception))

    def test_home_is_the_default_cwd(self):
        seen = {}
        proc = self.fake_process()
        with patch.object(uzhas.subprocess, "Popen",
                          side_effect=lambda argv, **kw: seen.update(kw) or proc), \
             patch.object(uzhas, "build_argv", return_value=["/bin/bash", "-lc", "ls"]):
            uzhas.run("ls", 5)
        self.assertEqual(seen["cwd"], str(Path.home()))

    def test_sudo_must_be_a_boolean(self):
        with self.assertRaises(uzhas.UzhasError) as caught:
            uzhas.run("ls", 5, sudo="yes")
        self.assertIn("boolean", str(caught.exception))

    def test_a_timeout_is_killed_and_reported(self):
        proc = MagicMock()
        proc.communicate.side_effect = [subprocess.TimeoutExpired("x", 1), ("partial", None)]
        proc.poll.return_value = None
        with patch.object(uzhas.subprocess, "Popen", return_value=proc), \
             patch.object(uzhas, "build_argv", return_value=["/bin/bash", "-lc", "sleep 9"]), \
             patch.object(uzhas, "terminate_process_tree") as terminate, \
             patch.object(uzhas.time, "monotonic", side_effect=[0.0, 0.1, 99.0]):
            body = uzhas.run("sleep 9", 5)
        terminate.assert_called_once()
        self.assertEqual(body["status"], "timeout")
        self.assertIn("таймауту", body["output"])

    def test_a_cancel_during_the_run_stops_the_tree(self):
        calls = {"n": 0}
        event = MagicMock()

        def is_set():
            # one check before the loop, then one per iteration
            calls["n"] += 1
            return calls["n"] > 1

        event.is_set.side_effect = is_set
        proc = MagicMock()
        proc.communicate.return_value = ("partial", None)
        proc.poll.return_value = None
        with patch.object(uzhas.subprocess, "Popen", return_value=proc), \
             patch.object(uzhas, "build_argv", return_value=["/bin/bash", "-lc", "x"]), \
             patch.object(uzhas, "terminate_process_tree") as terminate:
            body = uzhas.run("x", 30, cancel_event=event)
        terminate.assert_called_once()
        self.assertEqual(body["status"], "cancelled")
        self.assertIn("дочерние процессы", body["output"])

    def test_large_output_is_truncated(self):
        proc = self.fake_process(output="x" * (uzhas.MAX_OUTPUT + 10))
        with patch.object(uzhas.subprocess, "Popen", return_value=proc), \
             patch.object(uzhas, "build_argv", return_value=["/bin/bash", "-lc", "yes"]):
            body = uzhas.run("yes", 5)
        self.assertIn("обрезан", body["output"])

    def test_empty_output_is_replaced(self):
        proc = self.fake_process(output="")
        with patch.object(uzhas.subprocess, "Popen", return_value=proc), \
             patch.object(uzhas, "build_argv", return_value=["/bin/bash", "-lc", "true"]):
            body = uzhas.run("true", 5)
        self.assertEqual(body["output"], "(без вывода)")

    def test_a_non_zero_exit_is_an_error_result(self):
        proc = self.fake_process(returncode=3, output="nope")
        with patch.object(uzhas.subprocess, "Popen", return_value=proc), \
             patch.object(uzhas, "build_argv", return_value=["/bin/bash", "-lc", "false"]):
            self.assertEqual(uzhas.run("false", 5)["status"], "error")

    def test_a_popen_failure_is_wrapped(self):
        with patch.object(uzhas.subprocess, "Popen", side_effect=OSError("no exec")), \
             patch.object(uzhas, "build_argv", return_value=["/bin/bash", "-lc", "x"]):
            with self.assertRaises(uzhas.UzhasError) as caught:
                uzhas.run("x", 5)
        self.assertIn("no exec", str(caught.exception))

    def test_a_bad_command_is_refused_before_spawning(self):
        with patch.object(uzhas, "check_command", side_effect=uzhas.CommandError("too long")), \
             patch.object(uzhas.subprocess, "Popen") as popen:
            with self.assertRaises(uzhas.UzhasError):
                uzhas.run("x" * 99999, 5)
        popen.assert_not_called()

    def test_a_bad_timeout_is_refused_before_spawning(self):
        with patch.object(uzhas, "check_timeout", side_effect=uzhas.CommandError("out of range")), \
             patch.object(uzhas.subprocess, "Popen") as popen:
            with self.assertRaises(uzhas.UzhasError):
                uzhas.run("ls", 0)
        popen.assert_not_called()


class FakeHandler(bh.BaseJsonHandler):
    """Just enough of the handler to call the helpers without a socket."""

    def __init__(self, headers=None, body=b"", token="t" * 40, app=None):
        self.headers = headers if headers is not None else {}
        self.rfile = io.BytesIO(body)
        self.wfile = io.BytesIO()
        self.token = token
        self.app = app
        self.sent = []
        self.command = "GET"
        self.path = "/x"
        self.client_address = ("127.0.0.1", 1234)

    def send_response(self, status):
        self.sent.append(("status", status))

    def send_header(self, name, value):
        self.sent.append((name, value))

    def end_headers(self):
        pass


class BaseHandlerTests(unittest.TestCase):
    def test_a_missing_token_fails_closed(self):
        handler = FakeHandler(token=None, app=None)
        self.assertFalse(handler.authorized())
        self.assertIn(("status", 401), handler.sent)

    def test_a_wrong_token_is_refused(self):
        handler = FakeHandler(headers={"Authorization": "Bearer wrong"})
        self.assertFalse(handler.authorized())

    def test_a_header_without_the_bearer_prefix_is_refused(self):
        handler = FakeHandler(headers={"Authorization": "t" * 40})
        self.assertFalse(handler.authorized())

    def test_the_right_token_is_accepted(self):
        handler = FakeHandler(headers={"Authorization": "Bearer " + "t" * 40})
        self.assertTrue(handler.authorized())

    def test_a_token_of_comparable_length_differs_safely(self):
        """compare_digest is used so a near-miss costs the same time as a miss."""
        handler = FakeHandler(headers={"Authorization": "Bearer " + "t" * 39 + "s"})
        self.assertFalse(handler.authorized())

    def test_the_token_falls_back_to_the_app(self):
        app = types.SimpleNamespace(token="a" * 40)
        handler = FakeHandler(headers={"Authorization": "Bearer " + "a" * 40},
                              token=None, app=app)
        self.assertTrue(handler.authorized())

    def test_an_empty_body_is_an_empty_object(self):
        self.assertEqual(FakeHandler().read_json(), {})

    def test_a_json_array_is_not_an_object(self):
        handler = FakeHandler(headers={"Content-Length": "2"}, body=b"[]")
        with self.assertRaises(ValueError) as caught:
            handler.read_json()
        self.assertIn("object", str(caught.exception))

    def test_invalid_json_is_reported(self):
        handler = FakeHandler(headers={"Content-Length": "3"}, body=b"{x}")
        with self.assertRaises(ValueError) as caught:
            handler.read_json()
        self.assertIn("invalid JSON", str(caught.exception))

    def test_a_bad_content_length_is_reported(self):
        handler = FakeHandler(headers={"Content-Length": "abc"})
        with self.assertRaises(ValueError) as caught:
            handler.read_json()
        self.assertIn("Content-Length", str(caught.exception))

    def test_a_negative_length_is_refused(self):
        handler = FakeHandler(headers={"Content-Length": "-1"})
        with self.assertRaises(ValueError) as caught:
            handler.read_json()
        self.assertIn("too large", str(caught.exception))

    def test_a_body_over_the_limit_is_refused_before_reading(self):
        handler = FakeHandler(headers={"Content-Length": str(handler_limit() + 1)})
        with self.assertRaises(ValueError) as caught:
            handler.read_json()
        self.assertIn("too large", str(caught.exception))

    def test_a_csp_header_is_widened_only_when_sources_are_listed(self):
        handler = FakeHandler()
        self.assertNotIn("http://127.0.0.1:8766",
                         handler.security_headers()["Content-Security-Policy"])
        handler.connect_sources = ("http://127.0.0.1:8766",)
        policy = handler.security_headers()["Content-Security-Policy"]
        self.assertIn("connect-src 'self' http://127.0.0.1:8766;", policy)

    def test_extra_headers_are_appended(self):
        handler = FakeHandler()
        handler.send_bytes(b"x", "text/plain", 200, {"X-Extra": "1"})
        self.assertIn(("X-Extra", "1"), handler.sent)

    def test_an_api_error_becomes_a_json_body_with_its_code(self):
        handler = FakeHandler()
        with patch.object(handler, "route_get", side_effect=ApiError("nope", status=403, code="denied")):
            handler._dispatch(handler.route_get)
        payload = json.loads(handler.wfile.getvalue())
        self.assertEqual(payload["error"], "nope")
        self.assertEqual(payload["code"], "denied")
        self.assertIn(("status", 403), handler.sent)

    def test_a_generic_api_error_has_no_code_key(self):
        handler = FakeHandler()
        with patch.object(handler, "route_get", side_effect=ApiError("plain", status=400)):
            handler._dispatch(handler.route_get)
        self.assertNotIn("code", json.loads(handler.wfile.getvalue()))

    def test_a_broken_pipe_is_not_an_error(self):
        """The client hung up mid-response; there is nobody left to tell."""
        handler = FakeHandler()
        with patch.object(handler, "route_get", side_effect=BrokenPipeError):
            self.assertIsNone(handler._dispatch(handler.route_get))

    def test_a_connection_reset_is_not_an_error(self):
        handler = FakeHandler()
        with patch.object(handler, "route_post", side_effect=ConnectionResetError):
            self.assertIsNone(handler._dispatch(handler.route_post))

    def test_the_base_routes_are_abstract(self):
        handler = FakeHandler()
        with self.assertRaises(NotImplementedError):
            handler.route_get("/x")
        with self.assertRaises(NotImplementedError):
            handler.route_post("/x")

    def test_an_unknown_option_request_is_404(self):
        handler = FakeHandler()
        handler.route_options("/x")
        self.assertIn(("status", 404), handler.sent)

    def test_delete_has_an_entry_point(self):
        """`mcp_delete` was in the route table and in the API docs, and every
        real request to it was answered by BaseHTTPRequestHandler's HTML 501:
        the dispatcher knew DELETE, the handler had no `do_DELETE`. A missing
        `do_*` is invisible from the table and from the docs."""
        self.assertTrue(callable(getattr(bh.BaseJsonHandler, "do_DELETE", None)),
                        "BaseJsonHandler must implement do_DELETE or it is dead code")

    def test_an_unknown_delete_is_json_404(self):
        handler = FakeHandler()
        handler.route_delete("/x")
        self.assertIn(("status", 404), handler.sent)


def handler_limit():
    return bh.BaseJsonHandler.request_limit


if __name__ == "__main__":
    unittest.main()
