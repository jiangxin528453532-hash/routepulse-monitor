# RoutePulse

A small, local-first network quality monitor for comparing VPS links, a NAS,
home gateways, or other endpoints you own or are authorized to test.
It records observations instead of relying on a single speed-test snapshot.

**Status:** early v0.1.0 preview. No external dependencies, telemetry, account,
or hosted service. ICMP requires system ping on Linux/macOS; TCP is portable
where Python and system time-zone data are available.

## Quick start / 快速开始

Requires Python 3.10+ and time-zone data (usually pre-installed on Linux/macOS).
Clone/download, then run from the project directory:

```sh
cp config.example.json config.local.json
python3 -m routepulse collect --config config.local.json --rounds 3
python3 -m routepulse report --config config.local.json --hours 24
```

Open `data/report.html` in a browser. The example tests loopback only.
If ping is missing or blocked, the report records a probe error rather than
silently calling that packet loss.

Configure your **own** destinations in `config.local.json`. For example:
```json
{"label": "My VPS TCP", "host": "YOUR-AUTHORIZED-HOST", "method": "tcp", "port": 443}
```
Replace the placeholder, and only check a TCP port you are authorized to test.
Add each target to the existing `targets` list. By default, start a probe round
every 30 seconds, with up to 8 concurrent probes; Ctrl+C stops collection.
Use one collector per CSV. Keep private IP addresses, CSV, and reports local.

For a long comparison, run `collect` without `--rounds` on the **same Mac/NAS**
where you normally use the internet connection. Leave it running over multiple
peak periods. Compare reports using the same observation interval and method.
`--hours 0` summarizes all saved observations; CSV timestamps are UTC.
Peak hours are configurable, default 20:00–22:00 Asia/Shanghai (end exclusive),
with overnight windows supported.

### What each metric means

- ICMP: one echo request per round. Timeout rate = recognized timeout / (successful
  replies + recognized timeouts); tool, DNS, or permission failures are counted
  separately as errors. This is a sampled no-reply rate, not proof of throughput.
- TCP: elapsed connect time includes DNS; timeouts are not ICMP packet loss.
  Errors include refused connections. System DNS and multiple address attempts
  can make real duration exceed a socket timeout.
- P50/P95: linearly interpolated percentiles of successful samples, in ms.
- Jitter: mean absolute difference between consecutive successful RTTs; skip
  failed observations and gaps > 2.5 intervals + timeout + 1 s. Not RFC 3550 jitter.
- Longest consecutive timeouts: count of observed adjacent timeouts, not an
  outage duration. Missing measurements do not count as loss.
- Do not directly compare ICMP latency to TCP connect times, or report server
  routing/return paths or a provider's IP reputation based on these measurements.

## Development

```sh
python3 -m unittest discover -s tests -v
```

The test suite runs offline with a loopback TCP server and synthetic observations;
no requests to real VPS hosts or other third parties. The CI workflow is included
as a proposed configuration, not a claim that GitHub Actions has run.

## Roadmap

- Validate Linux/macOS ICMP on real equipment and compare overnight results.
- Add rotation/retention of long-running CSV data, and optional CSV import.
- Collect real issue reports before expanding scope; keep dependency-free operation.

## Privacy / 使用须知

Data are stored in your chosen CSV and report location. Reports contain the
configured destination names and addresses. No hidden uploads or default public
targets. Do not commit private configuration, logs, reports or credentials.
This is a diagnostic tool, not a penetration testing or mass-scanning tool.

Released under the MIT License. See [LICENSE](LICENSE).
