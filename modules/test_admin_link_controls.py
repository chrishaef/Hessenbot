# Unit tests for admin LoRa TX / MQTT quick toggles (no radio).
import os
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from modules import admin_link_controls as alc
from modules import host_power
from modules import link_status as ls


class AdminLinkControlsTests(unittest.TestCase):
    def test_set_lora_tx_enabled_writes_config(self):
        class LoraMsg:
            def __init__(self):
                self.tx_enabled = True

            def CopyFrom(self, other):
                self.tx_enabled = other.tx_enabled

        current = LoraMsg()
        store = types.SimpleNamespace(lora=current)
        node = types.SimpleNamespace(localConfig=store, moduleConfig=None)
        written = {}

        def fake_write(n, kind, section, candidate):
            written["args"] = (kind, section, candidate.tx_enabled)
            current.tx_enabled = candidate.tx_enabled

        with patch.object(alc, "_first_connected_iface_id", return_value=(1, None)):
            with patch(
                "modules.admin_web_ops._local_node_for_iface",
                return_value=(node, None),
            ):
                with patch("modules.admin_node_config.write_section", side_effect=fake_write):
                    ok, msg = alc.set_lora_tx_enabled(False)
        self.assertTrue(ok)
        self.assertFalse(current.tx_enabled)
        self.assertEqual(written["args"], ("config", "lora", False))
        self.assertIn("aus", msg)

    def test_set_mqtt_enabled_writes_module_config(self):
        class MqttMsg:
            def __init__(self):
                self.enabled = True

            def CopyFrom(self, other):
                self.enabled = other.enabled

        current = MqttMsg()
        store = types.SimpleNamespace(mqtt=current)
        node = types.SimpleNamespace(localConfig=None, moduleConfig=store)
        written = {}

        def fake_write(n, kind, section, candidate):
            written["args"] = (kind, section, candidate.enabled)
            current.enabled = candidate.enabled

        with patch.object(alc, "_first_connected_iface_id", return_value=(1, None)):
            with patch(
                "modules.admin_web_ops._local_node_for_iface",
                return_value=(node, None),
            ):
                with patch("modules.admin_node_config.write_section", side_effect=fake_write):
                    ok, msg = alc.set_mqtt_enabled(False)
        self.assertTrue(ok)
        self.assertFalse(current.enabled)
        self.assertEqual(written["args"], ("module", "mqtt", False))
        self.assertIn("MQTT", msg)

    def test_set_mqtt_enabled_true_persists_in_cache(self):
        class MqttMsg:
            def __init__(self):
                self.enabled = False

            def CopyFrom(self, other):
                self.enabled = other.enabled

        current = MqttMsg()
        node = types.SimpleNamespace(
            localConfig=None, moduleConfig=types.SimpleNamespace(mqtt=current)
        )

        def fake_write(n, kind, section, candidate):
            current.CopyFrom(candidate)

        with patch.object(alc, "_first_connected_iface_id", return_value=(1, None)):
            with patch(
                "modules.admin_web_ops._local_node_for_iface",
                return_value=(node, None),
            ):
                with patch("modules.admin_node_config.write_section", side_effect=fake_write):
                    ok, msg = alc.set_mqtt_enabled(True)
        self.assertTrue(ok)
        self.assertTrue(current.enabled)
        self.assertIn("an", msg)

    def test_no_interface_returns_error(self):
        with patch.object(
            alc, "_first_connected_iface_id", return_value=(None, "Kein verbundenes Interface.")
        ):
            ok, msg = alc.set_lora_tx_enabled(True)
        self.assertFalse(ok)
        self.assertIn("Interface", msg)


class HostPowerTests(unittest.TestCase):
    def test_helper_unavailable(self):
        with patch.object(host_power, "helper_available", return_value=False):
            ok, msg = host_power.request_poweroff()
        self.assertFalse(ok)
        self.assertIn("Helper", msg)

    def test_reboot_helper_unavailable(self):
        with patch.object(host_power, "helper_available", return_value=False):
            ok, msg = host_power.request_reboot()
        self.assertFalse(ok)
        self.assertIn("Helper", msg)

    def test_unknown_action(self):
        ok, msg = host_power.request_action("hibernate")
        self.assertFalse(ok)
        self.assertIn("Unbekannte", msg)

    def test_request_action_writes_reboot(self):
        with tempfile.TemporaryDirectory() as tmp:
            req_dir = os.path.join(tmp, "req")
            res_dir = os.path.join(tmp, "res")
            os.makedirs(req_dir)
            os.makedirs(res_dir)
            path_unit = os.path.join(tmp, "hessenbot-hostpower.path")
            with open(path_unit, "w", encoding="utf-8") as fh:
                fh.write("unit\n")
            with patch.dict(
                os.environ,
                {
                    "HB_HOSTPOWER_REQUEST_DIR": req_dir,
                    "HB_HOSTPOWER_RESULT_DIR": res_dir,
                    "SYSTEMD_DIR": tmp,
                },
                clear=False,
            ):
                # Acknowledge immediately via side-effect while waiting
                def fake_read():
                    path = os.path.join(req_dir, "request")
                    if not os.path.isfile(path):
                        return None
                    line = open(path, encoding="utf-8").read().strip()
                    action, _, nonce = line.partition(" ")
                    return {"ok": True, "nonce": nonce, "message": action}

                with patch.object(host_power, "_read_result", side_effect=fake_read):
                    ok, msg = host_power.request_reboot(timeout=2.0, poll=0.05)
            self.assertTrue(ok)
            self.assertTrue(msg)


class LinkStatusAdminRenderTests(unittest.TestCase):
    def _link(self):
        return {
            "hardware": [
                {
                    "interface": 1,
                    "type": "tcp",
                    "type_label": "TCP",
                    "state": "ok",
                    "text": "Verbunden",
                    "detail": "",
                    "connected": True,
                    "last_rx_ts": None,
                    "last_rx_age_sec": None,
                    "mqtt_enabled": True,
                    "tx_enabled": True,
                }
            ],
            "mqtt": {
                "state": "ok",
                "text": "Verbunden",
                "detail": "",
                "node_enabled": True,
                "last_rx_ts": None,
                "last_rx_age_sec": None,
            },
            "rates": {
                "lora": {
                    "building": False,
                    "in": {"per_hour": 10, "series": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]},
                    "out": {"per_hour": 3, "series": [0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1]},
                },
                "mqtt": {
                    "building": False,
                    "in": {"per_hour": 20, "series": [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13]},
                    "out": {"per_hour": 5, "series": [1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0]},
                },
            },
        }

    def test_tiles_have_kpi_without_switches(self):
        html = ls.render_link_status_rows(self._link(), can_control=True)
        self.assertNotIn("LoRa TX", html)
        self.assertNotIn('data-link-control="lora_tx"', html)
        self.assertNotIn("admin-link-switch", html)
        self.assertIn("metric-card", html)
        self.assertIn("In ≈", html)
        self.assertIn("Out ≈", html)
        self.assertIn("Pakete/h", html)
        self.assertIn("spark-line--in", html)
        self.assertIn("spark-line--out", html)

    def test_system_bar_has_switches(self):
        controls = {"lora_tx_enabled": True, "mqtt_enabled": False}
        html = ls.render_link_controls_bar(controls, can_control=True)
        self.assertIn("LoRa TX", html)
        self.assertIn("MQTT", html)
        self.assertIn('data-link-control="lora_tx"', html)
        self.assertIn('data-link-control="mqtt"', html)
        self.assertIn("admin-link-controls", html)
        self.assertIn("admin-link-switches", html)
        self.assertEqual(html.count("link-control-switch"), 2)
        self.assertIn("checked", html)  # LoRa TX on
        self.assertEqual(html.count(" checked"), 1)

    def test_system_bar_accepts_extra_action(self):
        html = ls.render_link_controls_bar(
            {"lora_tx_enabled": False, "mqtt_enabled": False},
            can_control=True,
            extra_html='<button type="button" class="btn btn-danger">Herunterfahren</button>',
        )
        self.assertIn("Herunterfahren", html)
        self.assertNotIn(" checked", html)

    def test_unknown_control_state_not_checked(self):
        html = ls.render_link_controls_bar(
            {"lora_tx_enabled": None, "mqtt_enabled": None}, can_control=True
        )
        self.assertNotIn(" checked", html)
        self.assertIn(" disabled", html)


class HostMetricsRenderTests(unittest.TestCase):
    def test_host_metrics_include_gauges(self):
        from modules import web_dashboard as wd

        payload = {
            "uptime": "up 1 hour",
            "memory": "500 / 1000 MB frei",
            "disk": "10G frei von 50G",
            "memory_pct": 50.0,
            "disk_pct": 80.0,
            "cpu_pct": 12.3,
            "cpu_temp_c": 45.0,
            "history": [],
            "sample_sec": 5,
        }
        with patch.object(wd, "ensure_host_metrics_sampler"):
            with patch.object(wd, "get_host_metrics_payload", return_value=payload):
                html = wd.render_host_metrics_html()
        self.assertIn("host-gauge", html)
        self.assertIn('data-host="memory_pct"', html)
        self.assertIn('data-host="disk_pct"', html)
        self.assertIn("host-metric-value", html)
        self.assertIn("host-metrics.js?v=5", html)
        # Prefer full host-telemetry layout tests in test_host_telemetry.py


class AdminOverviewFlaskTests(unittest.TestCase):
    def setUp(self):
        import shutil
        import tempfile

        self._tmpdir = tempfile.TemporaryDirectory()
        self._cwd = os.getcwd()
        repo = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        os.chdir(self._tmpdir.name)
        os.makedirs("data", exist_ok=True)
        os.makedirs("logs", exist_ok=True)
        shutil.copy(os.path.join(repo, "config.template"), "config.ini")

        from modules.admin_web import create_app

        self.app = create_app(
            alert_path="alert.txt",
            news_path="news.txt",
            log_dir="logs",
            admin_username="admin",
            admin_password="demopass99",
            secret_key="test-secret-admin-switches",
            users_db_path="data/web_users.db",
        )
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

    def tearDown(self):
        os.chdir(self._cwd)
        self._tmpdir.cleanup()

    def _login(self):
        return self.client.post(
            "/admin",
            data={"username": "admin", "password": "demopass99"},
            follow_redirects=False,
        )

    def _csrf_headers(self):
        from modules import admin_web_auth as awa

        with self.client.session_transaction() as sess:
            token = awa.ensure_csrf_token(sess)
        return {"X-CSRF-Token": token}, token

    def test_choose_has_system_row_and_gauges(self):
        self._login()
        fake_dash = {
            "log": {"errors": [], "warnings": []},
            "want_ack_on_dm": False,
            "dm_delivery_24h": None,
        }
        with patch("modules.host_power.helper_available", return_value=True):
            with patch("modules.host_update.helper_available", return_value=True):
                with patch(
                    "modules.host_update.update_available", return_value=True
                ):
                    with patch(
                        "modules.web_dashboard.collect_dashboard", return_value=fake_dash
                    ):
                        with patch(
                            "modules.web_dashboard.render_admin_log_alerts_html",
                            return_value="<div></div>",
                        ):
                            with patch(
                                "modules.web_dashboard.render_host_metrics_html",
                                return_value='<div id="host-metrics"><div class="host-gauge"></div></div>',
                            ):
                                with patch(
                                    "modules.link_status.collect_link_status",
                                    return_value={
                                        "html": "<div>kpi</div>",
                                        "controls": {
                                            "lora_tx_enabled": True,
                                            "mqtt_enabled": False,
                                        },
                                        "hardware": [],
                                        "mqtt": {},
                                        "rates": {},
                                        "can_control": True,
                                        "ts": 0,
                                    },
                                ):
                                    r = self.client.get("/choose")
        self.assertEqual(r.status_code, 200)
        body = r.get_data(as_text=True)
        self.assertIn("Software Update", body)
        self.assertNotIn("admin-update-badge", body)
        self.assertIn("/api/admin/host-update", body)
        self.assertIn("host-update.js?v=5", body)
        self.assertIn("host-shutdown.js?v=5", body)
        self.assertIn("admin-system-block", body)
        self.assertIn("admin-system-action-slot", body)
        self.assertIn("btn-outline-danger btn-sm admin-shutdown-btn", body)
        self.assertIn("btn-outline-danger btn-sm admin-reboot-btn", body)
        self.assertIn("btn-outline-primary btn-sm admin-update-btn", body)
        self.assertIn(">Neustarten…</button>", body)
        self.assertIn(">Herunterfahren…</button>", body)
        self.assertLess(
            body.index("Software Update"),
            body.index(">Neustarten…</button>"),
        )
        self.assertLess(
            body.index(">Neustarten…</button>"),
            body.index(">Herunterfahren…</button>"),
        )
        self.assertIn("admin-link-switches", body)
        self.assertNotIn("System Herunterfahren", body)
        self.assertIn("admin-link-controls", body)
        self.assertIn('data-link-control="mqtt"', body)
        self.assertIn("link-status.js?v=8", body)
        self.assertIn("host-gauge", body)
        self.assertIn("/api/admin/host-reboot", body)
        self.assertNotIn("admin-shutdown-box", body)
        self.assertIn("data-update-panel", body)
        self.assertIn("data-shutdown-panel", body)

    def test_software_update_button_visible_when_current(self):
        """Helper + right → button stays visible even if ahead-check says current."""
        self._login()
        fake_dash = {
            "log": {"errors": [], "warnings": []},
            "want_ack_on_dm": False,
            "dm_delivery_24h": None,
        }
        with patch("modules.host_power.helper_available", return_value=True):
            with patch("modules.host_update.helper_available", return_value=True):
                with patch(
                    "modules.host_update.update_available", return_value=False
                ):
                    with patch(
                        "modules.host_update.update_running", return_value=False
                    ):
                        with patch(
                            "modules.web_dashboard.collect_dashboard",
                            return_value=fake_dash,
                        ):
                            with patch(
                                "modules.web_dashboard.render_admin_log_alerts_html",
                                return_value="<div></div>",
                            ):
                                with patch(
                                    "modules.web_dashboard.render_host_metrics_html",
                                    return_value='<div id="host-metrics"></div>',
                                ):
                                    with patch(
                                        "modules.link_status.collect_link_status",
                                        return_value={
                                            "html": "<div>kpi</div>",
                                            "controls": {
                                                "lora_tx_enabled": True,
                                                "mqtt_enabled": False,
                                            },
                                            "hardware": [],
                                            "mqtt": {},
                                            "rates": {},
                                            "can_control": True,
                                            "ts": 0,
                                        },
                                    ):
                                        r = self.client.get("/choose")
        self.assertEqual(r.status_code, 200)
        body = r.get_data(as_text=True)
        self.assertIn("Software Update", body)
        self.assertIn("admin-update-btn", body)
        self.assertIn("prüft origin/main", body)
        self.assertNotIn("disabled", body.split("admin-update-btn", 1)[1][:120])
        self.assertIn("host-update.js?v=5", body)
        self.assertIn("admin-system-action-slot", body)
        self.assertIn(">Herunterfahren…</button>", body)

    def test_software_update_button_disabled_without_helper(self):
        self._login()
        fake_dash = {
            "log": {"errors": [], "warnings": []},
            "want_ack_on_dm": False,
            "dm_delivery_24h": None,
        }
        with patch("modules.host_power.helper_available", return_value=True):
            with patch("modules.host_update.helper_available", return_value=False):
                with patch(
                    "modules.web_dashboard.collect_dashboard",
                    return_value=fake_dash,
                ):
                    with patch(
                        "modules.web_dashboard.render_admin_log_alerts_html",
                        return_value="<div></div>",
                    ):
                        with patch(
                            "modules.web_dashboard.render_host_metrics_html",
                            return_value='<div id="host-metrics"></div>',
                        ):
                            with patch(
                                "modules.link_status.collect_link_status",
                                return_value={
                                    "html": "<div>kpi</div>",
                                    "controls": {
                                        "lora_tx_enabled": True,
                                        "mqtt_enabled": False,
                                    },
                                    "hardware": [],
                                    "mqtt": {},
                                    "rates": {},
                                    "can_control": True,
                                    "ts": 0,
                                },
                            ):
                                r = self.client.get("/choose")
        self.assertEqual(r.status_code, 200)
        body = r.get_data(as_text=True)
        self.assertIn("Software Update", body)
        self.assertIn("admin-update-btn", body)
        self.assertIn("Update-Helper fehlt", body)
        self.assertIn('admin-update-btn" disabled', body)

    def test_manager_without_host_rights_hides_host_buttons(self):
        """Non-admins keep no Software Update / Neustarten / Herunterfahren by default."""
        from modules import admin_web_auth as awa

        user_store = self.app.config["ACP_USER_STORE"]
        uname = f"opsmgr_{os.getpid()}"
        ok, msg, mid = user_store.create_user(
            username=uname, password="demopass99", role=awa.ROLE_MANAGER
        )
        self.assertTrue(ok, msg)
        self.addCleanup(lambda: user_store.delete_user(mid) if mid else None)
        r = self.client.post(
            "/admin",
            data={"username": uname, "password": "demopass99"},
            follow_redirects=False,
        )
        self.assertIn(r.status_code, (302, 303))
        fake_dash = {
            "log": {"errors": [], "warnings": []},
            "want_ack_on_dm": False,
            "dm_delivery_24h": None,
        }
        with patch("modules.host_power.helper_available", return_value=True):
            with patch("modules.host_update.helper_available", return_value=True):
                with patch(
                    "modules.host_update.update_available", return_value=True
                ):
                    with patch(
                        "modules.web_dashboard.collect_dashboard",
                        return_value=fake_dash,
                    ):
                        with patch(
                            "modules.web_dashboard.render_admin_log_alerts_html",
                            return_value="<div></div>",
                        ):
                            with patch(
                                "modules.web_dashboard.render_host_metrics_html",
                                return_value='<div id="host-metrics"></div>',
                            ):
                                with patch(
                                    "modules.link_status.collect_link_status",
                                    return_value={
                                        "html": "<div>kpi</div>",
                                        "controls": {
                                            "lora_tx_enabled": True,
                                            "mqtt_enabled": False,
                                        },
                                        "hardware": [],
                                        "mqtt": {},
                                        "rates": {},
                                        "can_control": False,
                                        "ts": 0,
                                    },
                                ):
                                    page = self.client.get("/choose")
        self.assertEqual(page.status_code, 200)
        body = page.get_data(as_text=True)
        self.assertNotIn("Software Update", body)
        self.assertNotIn("admin-update-btn", body)
        self.assertNotIn("admin-reboot-btn", body)
        self.assertNotIn("admin-shutdown-btn", body)
        self.assertNotIn(">Neustarten…</button>", body)
        self.assertNotIn(">Herunterfahren…</button>", body)
        denied = self.client.post(
            "/api/admin/host-reboot",
            json={"password": "demopass99", "csrf_token": "x"},
        )
        self.assertEqual(denied.status_code, 403)
        # LoRa TX / MQTT switches visible but disabled; control API denied.
        self.assertIn('data-link-control="lora_tx"', body)
        self.assertIn('data-link-control="mqtt"', body)
        self.assertGreaterEqual(body.count(" disabled"), 2)
        hdrs, token = self._csrf_headers()
        link_denied = self.client.post(
            "/api/admin/link-control",
            json={"control": "mqtt", "enabled": True, "csrf_token": token},
            headers=hdrs,
        )
        self.assertEqual(link_denied.status_code, 403)

    def test_link_control_mqtt_roundtrip(self):
        self._login()
        hdrs, token = self._csrf_headers()
        calls = []

        def fake_set(enabled, iface_id=None):
            calls.append(enabled)
            return True, f"MQTT {'an' if enabled else 'aus'}"

        with patch("modules.admin_link_controls.set_mqtt_enabled", side_effect=fake_set):
            r = self.client.post(
                "/api/admin/link-control",
                json={"control": "mqtt", "enabled": True, "csrf_token": token},
                headers=hdrs,
            )
            r2 = self.client.post(
                "/api/admin/link-control",
                json={"control": "mqtt", "enabled": False, "csrf_token": token},
                headers=hdrs,
            )
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["ok"])
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(r2.get_json()["ok"])
        self.assertEqual(calls, [True, False])

    def test_link_control_lora_tx_roundtrip(self):
        self._login()
        hdrs, token = self._csrf_headers()
        with patch(
            "modules.admin_link_controls.set_lora_tx_enabled",
            return_value=(True, "LoRa TX an"),
        ) as mocked:
            r = self.client.post(
                "/api/admin/link-control",
                json={"control": "lora_tx", "enabled": True, "csrf_token": token},
                headers=hdrs,
            )
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["ok"])
        mocked.assert_called_once_with(True)


if __name__ == "__main__":
    unittest.main()
