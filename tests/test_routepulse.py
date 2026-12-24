from datetime import datetime, timezone, timedelta
from pathlib import Path
import json
import socket
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
from routepulse.core import (
    Target, Settings, FIELDS, append_rows, group_rows, in_peak, load_config,
    metrics, percentile, ping_command, probe_icmp, probe_tcp, read_rows, row, valid_host,
)
from routepulse.report import render
from routepulse.cli import main


CONFIG = Settings((Target("test", "127.0.0.1", "tcp", 443),), 30, 3, "Asia/Shanghai", 20, 22)
BASE = datetime(2026, 12, 24, 12, tzinfo=timezone.utc)


def record(seconds, status, rtt=None, label="A"):
    return {
        "timestamp": (BASE+timedelta(seconds=seconds)).isoformat(),
        "label": label, "host": "localhost", "method": "tcp", "port": "443",
        "status": status, "latency_ms": "" if rtt is None else str(rtt), "detail": "",
        "time": BASE+timedelta(seconds=seconds), "rtt": rtt,
    }


class ConfigTests(unittest.TestCase):
    def test_valid_destinations(self):
        for value in ["127.0.0.1", "::1", "localhost", "example.com"]:
            self.assertTrue(valid_host(value),value)
        for value in ["-c", "https://foo", "foo;echo", "a..b", "a.-b", "224.0.0.1", "0.0.0.0"]:
            self.assertFalse(valid_host(value),value)

    def test_config_load(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"config.json"
            p.write_text(json.dumps({"targets":[{"label":"Test","host":"127.0.0.1","method":"tcp","port":443}]}))
            self.assertEqual(load_config(p).targets[0].port,443)

    def test_invalid_config(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"config.json"
            for item in [{"targets":[]},{"targets":[{"label":"x","host":"--help"}]},
                         {"targets":[{"label":"x","host":"localhost","method":"tcp","port":0}]},
                         {"targets":[{"label":"x","host":"localhost"}],"interval_seconds":0},
                         {"targets":[{"label":"x","host":"localhost"}],"peak_hours":[20,20]},
                         {"targets":[{"label":"x","host":"localhost"}]*2}]:
                p.write_text(json.dumps(item))
                with self.assertRaises(ValueError):
                    load_config(p)


class MetricTests(unittest.TestCase):
    def test_timeout_and_error_denominators(self):
        m=metrics([record(0,"ok",10), record(30,"ok",20),
                   record(60,"timeout"), record(90,"error")],80)
        self.assertEqual(m["samples"],4)
        self.assertAlmostEqual(m["timeout_rate"],100/3)
        self.assertEqual(m["error"],1)
        self.assertEqual(m["avg"],15)
        self.assertEqual(m["jitter"],10)
        self.assertEqual(m["p95"],19.5)

    def test_all_error_and_zero(self):
        self.assertIsNone(metrics([record(0,"error")],80)["timeout_rate"])
        self.assertIsNone(metrics([],80)["avg"])
        self.assertEqual(metrics([record(0,"ok",0)],80)["avg"],0)
        self.assertEqual(metrics([record(0,"timeout")],80)["timeout_rate"],100)

    def test_no_jitter_across_failure_or_gap(self):
        m=metrics([record(0,"ok",10),record(30,"timeout"),record(60,"ok",40),
                    record(600,"ok",5)],80)
        self.assertIsNone(m["jitter"])
        self.assertEqual(metrics([record(0,"timeout"),record(30,"timeout"),
                                  record(900,"timeout")],80)["longest_timeout_run"],2)

    def test_peak_timezone_and_rollover(self):
        self.assertTrue(in_peak(BASE,CONFIG))
        self.assertFalse(in_peak(BASE+timedelta(hours=2),CONFIG))
        overnight=Settings(CONFIG.targets,30,3,"Asia/Shanghai",22,2)
        self.assertTrue(in_peak(BASE+timedelta(hours=4),overnight))
        self.assertFalse(in_peak(BASE,overnight))

    def test_group_keeps_changed_address_separate(self):
        a=record(0,"ok",10); b=record(30,"ok",20)
        b["host"]="other.example"
        self.assertEqual(len(group_rows([a,b],CONFIG)),2)

    def test_interpolation(self):
        self.assertIsNone(percentile([],95))
        self.assertEqual(percentile([2],95),2)
        self.assertEqual(percentile([0,100],50),50)


class ProbeTests(unittest.TestCase):
    def test_platform_flags(self):
        target=Target("test","127.0.0.1","icmp")
        self.assertEqual(ping_command(target,1.5,"Linux")[-2:],[ "2", "127.0.0.1"])
        self.assertEqual(ping_command(target,1.5,"Darwin")[-2:],[ "1500", "127.0.0.1"])
        with self.assertRaises(ValueError):
            ping_command(Target("x","--help","icmp"),2,"Linux")

    def test_icmp_parse(self):
        t=Target("test","127.0.0.1","icmp")
        with patch("routepulse.core.platform.system", return_value="Linux"),              patch("routepulse.core.subprocess.run", return_value=subprocess.CompletedProcess([],0,"64 bytes: time=8.25 ms","")):
            self.assertEqual(probe_icmp(t,1)["latency_ms"],"8.250")
        with patch("routepulse.core.platform.system", return_value="Linux"),              patch("routepulse.core.subprocess.run", return_value=subprocess.CompletedProcess([],1,"100% packet loss","")):
            self.assertEqual(probe_icmp(t,1)["status"],"timeout")
        with patch("routepulse.core.platform.system", return_value="Linux"),              patch("routepulse.core.subprocess.run", side_effect=FileNotFoundError()):
            self.assertEqual(probe_icmp(t,1)["status"],"error")

    def test_real_tcp_loopback(self):
        with socket.socket() as server:
            server.bind(("127.0.0.1",0)); server.listen()
            r=probe_tcp(Target("local","127.0.0.1","tcp",server.getsockname()[1]),1)
            self.assertEqual(r["status"],"ok")
            self.assertGreaterEqual(float(r["latency_ms"]),0)
            server.settimeout(1)
            conn,_=server.accept()
            conn.close()

    def test_tcp_error_and_timeout_distinct(self):
        t=Target("test","localhost","tcp",443)
        with patch("routepulse.core.socket.create_connection", side_effect=ConnectionRefusedError()):
            self.assertEqual(probe_tcp(t,1)["status"],"error")
        with patch("routepulse.core.socket.create_connection", side_effect=TimeoutError()):
            self.assertEqual(probe_tcp(t,1)["status"],"timeout")


class IntegrationTests(unittest.TestCase):
    def test_csv_and_report_escaping(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"data.csv"; out=Path(d)/"report.html"
            t=Target("<script>alert(1)</script>","127.0.0.1","tcp",1)
            append_rows(p,[row(t,"ok",3.5)])
            append_rows(p,[row(t,"timeout",None)])
            records=read_rows(p)
            self.assertEqual(len(records),2)
            render(records,CONFIG,out)
            html=out.read_text()
            self.assertIn("&lt;script&gt;",html)
            self.assertNotIn("<script>alert",html)
            self.assertIn("50.00",html)

    def test_real_cli_round_and_report(self):
        with tempfile.TemporaryDirectory() as d, socket.socket() as server:
            server.bind(("127.0.0.1",0)); server.listen()
            path=Path(d); config=path/"config.json"; dest=path/"events.csv"; out=path/"report.html"
            config.write_text(json.dumps({"targets":[{"label":"Local TCP","host":"127.0.0.1","method":"tcp","port":server.getsockname()[1]}]}))
            self.assertEqual(main(["collect","--config",str(config),"--csv",str(dest),"--rounds","1"]),0)
            self.assertEqual(main(["report","--config",str(config),"--csv",str(dest),"--output",str(out)]),0)
            self.assertEqual(len(read_rows(dest)),1)
            self.assertTrue(out.is_file())
            conn,_=server.accept();conn.close()

    def test_schema_rejection(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"bad.csv";p.write_text("wrong,fields\n")
            with self.assertRaises(ValueError): read_rows(p)
            with self.assertRaises(ValueError): append_rows(p,[])

if __name__=="__main__":
    unittest.main()
