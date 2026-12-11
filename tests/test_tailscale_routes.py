from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from status_snapshot import CommandResult, build_snapshot


class TailscaleRouteScopeTests(unittest.TestCase):
    # Alternate HTTPS listeners must neither create collisions nor hide a
    # conflicting backend on the HTTPS listener managed by dev_stack.
    CASES = (
        (None, "http://127.0.0.1:9444", False, False),
        ("http://127.0.0.1:8000", "http://127.0.0.1:9444", True, False),
        ("http://127.0.0.1:9444", "http://127.0.0.1:8000", True, True),
    )

    def routes(self, primary, alternate):
        return {"Web": {
            "test.example.ts.net:443": {
                "Handlers": {"/": {"Proxy": primary}} if primary else {},
            },
            "test.example.ts.net:8443": {
                "Handlers": {"/": {"Proxy": alternate}},
            },
            "test.example.ts.net:8444": {
                "Handlers": {"/": {"Proxy": "http://127.0.0.1:8001"}},
            },
        }}

    def state(self, root):
        (root / "state-porterminal.json").write_text(json.dumps({
            "version": 1,
            "instances": {"porterminal": {
                "bind_host": "127.0.0.1", "port": 9444,
                "tailscale_enable": "true", "tailscale_path": "/",
            }},
        }))

    def test_cli_checks_only_https_443_in_json_and_text_status(self):
        for text_mode in (False, True):
            for primary, alternate, present, matches in self.CASES:
                with self.subTest(text_mode=text_mode, primary=primary), tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    self.state(root)
                    (root / "ss").write_text("#!/bin/sh\nexit 0\n")
                    (root / "tailscale").write_text(
                        "#!/usr/bin/env python3\n"
                        "import json, os, sys\n"
                        "if sys.argv[1:] == ['status', '--json']:\n"
                        "    print(json.dumps({'Self': {'DNSName': 'test.example.ts.net.'}}))\n"
                        "elif '--json' in sys.argv:\n"
                        "    if os.environ['TEST_TEXT_MODE'] == '1': sys.exit(1)\n"
                        "    print(os.environ['TEST_ROUTES'])\n"
                        "else:\n"
                        "    for host, config in json.loads(os.environ['TEST_ROUTES'])['Web'].items():\n"
                        "        print('https://' + host + ' (tailnet only)')\n"
                        "        for path, handler in config['Handlers'].items():\n"
                        "            print('|--', path, 'proxy', handler['Proxy'])\n"
                    )
                    for name in ('ss', 'tailscale'):
                        (root / name).chmod(0o755)
                    result = subprocess.run(
                        [str(ROOT / "dev_stack"), "porterminal", "status"],
                        capture_output=True, text=True, timeout=10,
                        env={**os.environ, "HOME": str(root), "NO_COLOR": "1",
                             "PATH": f"{root}:{os.environ['PATH']}",
                             "DEV_STACK_HOME": str(root / "dev-stack-home"),
                             "DEV_STACK_STATE_ROOT": str(root),
                             "TEST_TEXT_MODE": str(int(text_mode)),
                             "TEST_ROUTES": json.dumps(self.routes(primary, alternate))},
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    expected = f"present={'yes' if present else 'no'}  backend_match={'yes' if matches else 'no'}"
                    self.assertIn(expected, result.stdout)

    def test_dashboard_does_not_mix_routes_on_different_https_ports(self):
        for primary, alternate, present, matches in self.CASES:
            with self.subTest(primary=primary), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                self.state(root)
                responses = {
                    ('tailscale', 'status', '--json'): CommandResult(0, json.dumps({
                        'Self': {'DNSName': 'test.example.ts.net.'},
                    }), ''),
                    ('tailscale', 'serve', 'status', '--json'): CommandResult(
                        0, json.dumps(self.routes(primary, alternate)), ''),
                }
                runner = Mock()
                runner.run.side_effect = lambda argv: responses.get(
                    tuple(argv), CommandResult(127, '', 'not configured'))
                snapshot = build_snapshot(state_root=root, sys_class_net=root / 'net', runner=runner)
                service = next(s for s in snapshot['services'] if s['id'] == 'porterminal')
                self.assertEqual(service['route']['present'], matches)
                self.assertEqual(service['url'], 'https://test.example.ts.net/' if matches else None)


if __name__ == "__main__":
    unittest.main()
