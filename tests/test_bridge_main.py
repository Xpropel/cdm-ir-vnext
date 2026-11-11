"""INT-0: the bridge process turns assist prewarm on in ``main()``, before ``serve()``
(``serve()`` alone, as tests and embedders call it, leaves it off), and stops its assist
jobs when it ends, SIGTERM included. Nothing here listens on a fixed port."""

from __future__ import annotations

import contextlib
import io
import os
import signal
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cdm_ir.vnext import server as bridge
from cdm_ir.vnext.runtime import assist_prewarm_enabled, enable_assist_prewarm


class FakeServer:
    def __init__(self, serving) -> None:
        self.serving = serving
        self.closed = False

    def serve_forever(self) -> None:
        self.serving()

    def server_close(self) -> None:
        self.closed = True


class MainTests(unittest.TestCase):
    def setUp(self) -> None:
        enable_assist_prewarm(False)
        self.addCleanup(enable_assist_prewarm, False)

    def run_main(self, serving) -> tuple[object, list[bool], FakeServer, mock.Mock, mock.Mock]:
        """``main()`` with ``serve_forever`` doing ``serving``: what it returned or raised,
        whether prewarm was on when ``serve()`` ran, the server, and the two patched calls."""

        seen: list[bool] = []
        server = FakeServer(serving)

        def serve() -> FakeServer:
            seen.append(assist_prewarm_enabled())
            return server

        with mock.patch.object(bridge, "serve", serve), \
                mock.patch("cdm_ir.vnext.runtime.close_assist_jobs") as closed, \
                mock.patch.object(bridge.signal, "signal") as installed, \
                contextlib.redirect_stderr(io.StringIO()):
            try:
                outcome: object = bridge.main()
            except SystemExit as stop:
                outcome = stop
        return outcome, seen, server, closed, installed

    def test_prewarm_is_on_before_serve_and_jobs_close_after_the_server(self) -> None:
        def interrupted() -> None:
            raise KeyboardInterrupt

        outcome, seen, server, closed, installed = self.run_main(interrupted)
        self.assertEqual(outcome, 0)
        self.assertEqual(seen, [True])
        self.assertTrue(server.closed)
        closed.assert_called_once_with()
        installed.assert_called_once_with(signal.SIGTERM, bridge._exit_on_sigterm)

    def test_sigterm_ends_the_loop_through_finally(self) -> None:
        def terminated() -> None:
            bridge._exit_on_sigterm(signal.SIGTERM, None)

        outcome, _seen, server, closed, _installed = self.run_main(terminated)
        self.assertIsInstance(outcome, SystemExit)
        self.assertEqual(outcome.code, 128 + signal.SIGTERM)
        self.assertTrue(server.closed)
        closed.assert_called_once_with()

    def test_a_bridge_that_does_not_start_installs_nothing(self) -> None:
        def failing() -> bridge.BridgeServer:
            raise bridge.BridgeError("bind_failed", "taken")

        with mock.patch.object(bridge, "serve", failing), \
                mock.patch("cdm_ir.vnext.runtime.close_assist_jobs") as closed, \
                mock.patch.object(bridge.signal, "signal") as installed, \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(bridge.main(), 2)
        installed.assert_not_called()
        closed.assert_not_called()


class ServeTests(unittest.TestCase):
    def test_serve_alone_leaves_prewarm_off(self) -> None:
        enable_assist_prewarm(False)
        self.addCleanup(enable_assist_prewarm, False)
        tmp = tempfile.TemporaryDirectory(prefix="int0-serve-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        environ = {key: value for key, value in os.environ.items() if key not in ("CADH_PREWARM",)}
        with mock.patch.dict(os.environ, environ, clear=True), \
                mock.patch.object(bridge.BridgeApp, "start_health_probe", lambda _app: None), \
                contextlib.redirect_stderr(io.StringIO()):
            server = bridge.serve(
                outputs_dir=root / "outputs", runtime_dir=root / "runtime", port=0, write_port_file=False,
            )
        self.addCleanup(server.server_close)
        self.assertNotEqual(server.server_address[1], 0)
        self.assertFalse(assist_prewarm_enabled())


if __name__ == "__main__":
    unittest.main()
