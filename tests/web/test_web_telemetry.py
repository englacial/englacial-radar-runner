"""The telemetry page: rows sampled from the sensor logs without reading them, torn lines, logs
of another boot, and the plots."""
import os
import re

import pytest

from web_rig import BOOT_NOW, BOOT_OLD, Rig
from radar_runner.web import plot, sensors

HEADER = ["soc_temp_c", "load1", "nvme_free_gb", "nvme0_temp_c"]


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    r.fresh()
    return r


def rows(n, start=0.0, step=1.0):
    return [(start + i * step, [round(40 + i * 0.001, 3), 0.5, 900.0, 39.85]) for i in range(n)]


def directory(rig):
    return sensors.boot_directory([str(rig.data / "telemetry")], BOOT_NOW)


def count_reads(monkeypatch):
    read = {"calls": 0, "bytes": 0}
    real = os.pread

    def pread(fd, n, offset):
        block = real(fd, n, offset)
        read["calls"] += 1
        read["bytes"] += len(block)
        return block
    monkeypatch.setattr(sensors.os, "pread", pread)
    return read


# ---------------------------------------------------------------- sampling

def test_rows_of_the_wanted_time_are_sampled_in_order_with_the_newest_last(rig):
    path = rig.sensor_log("pi", HEADER, rows(20000))
    columns, found = sensors.sample(os.path.dirname(path), os.path.basename(path), 15000.0, 100)
    assert columns == ["time_utc", "uptime_s"] + HEADER
    times = [t for t, _ in found]
    assert times == sorted(times) and times[0] >= 15000.0 and times[-1] == 19999.0
    assert 90 <= len(found) <= 101
    assert max(b - a for a, b in zip(times, times[1:])) < 150          # spread over the whole time


def test_a_huge_log_costs_a_bounded_number_of_small_reads(rig, monkeypatch):
    line = b"2026-11-20T00:00:00.000Z,%012.3f,48.5,0.5,900.0,39.85\n"
    path = rig.sensor_log("pi", HEADER, [])
    with open(path, "ab") as f:
        for block in range(300):                                        # 3 million rows, 165 MB
            f.write(b"".join(line % (block * 10000 + i) for i in range(10000)))
    assert os.path.getsize(path) > 150e6
    read = count_reads(monkeypatch)
    out = sensors.series(os.path.dirname(path), "pi", ["soc_temp_c"], 3000000 - 6 * 3600.0, 240)
    values = out["soc_temp_c"]
    assert 200 <= len(values) <= 240 and values[-1][0] == 2999999.0 and values[0][0] >= 3000000 - 6 * 3600.0
    assert read["calls"] <= sensors.BISECT_STEPS + 240 + 20
    assert read["bytes"] <= (sensors.BISECT_STEPS + 240 + 20) * sensors.BLOCK < 700000


def test_a_small_log_gives_every_row_once(rig):
    path = rig.sensor_log("pi", HEADER, rows(7))
    _, found = sensors.sample(os.path.dirname(path), os.path.basename(path), 0.0, 240)
    assert [t for t, _ in found] == [0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0]


@pytest.mark.parametrize("end", [b"2026-11-20T00:00:00.000Z,99999.000,1.0,0.5", b"2026-11-20T00:00:00.000Z,99999.0",
                                 b"2026", b"\xff\xfe"])
def test_a_last_line_without_its_newline_is_never_used(rig, end):
    path = rig.sensor_log("pi", HEADER, rows(50), end=end)
    _, found = sensors.sample(os.path.dirname(path), os.path.basename(path), 0.0, 240)
    assert [t for t, _ in found][-1] == 49.0 and len(found) == 50


def test_damaged_rows_are_skipped(rig):
    path = rig.sensor_log("pi", HEADER, rows(5))
    with open(path, "ab") as f:
        f.write(b"garbage\n2026,notanumber,1,2,3,4\n2026,5.000,1,2\n\n2026,nan,1,2,3,4\n"
                b"2026-11-20T00:00:00.000Z,6.000,,x,900.0,inf\n")
    out = sensors.series(os.path.dirname(path), "pi", HEADER, 0.0, 240)
    assert [t for t, _ in out["soc_temp_c"]] == [0.0, 1.0, 2.0, 3.0, 4.0]      # the empty field is no reading
    assert out["nvme_free_gb"][-1] == (6.0, 900.0) and out["nvme0_temp_c"][-1][0] == 4.0


@pytest.mark.parametrize("content", [b"", b"no newline at all", b"other,header\n1,2\n", b"\n\n\n", b"\x00" * 10000])
def test_a_file_that_is_not_a_sensor_log_gives_nothing(rig, content):
    path = rig.sensor_log("pi", HEADER, [])
    path.write_bytes(content)
    assert sensors.sample(os.path.dirname(path), os.path.basename(path), 0.0, 240) == ([], [])


def test_the_current_file_and_the_one_before_are_used(rig):
    rig.sensor_log("pi", HEADER, rows(100, 0.0), seq=1)
    rig.sensor_log("pi", HEADER, rows(100, 100.0), seq=2)
    rig.sensor_log("pi", HEADER, rows(100, 200.0), seq=3)
    out = sensors.series(directory(rig), "pi", ["soc_temp_c"], 0.0, 240)["soc_temp_c"]
    assert out[0][0] == 100.0 and out[-1][0] == 299.0 and len(out) == 200


def test_only_the_logs_of_this_boot_are_used(rig):
    rig.sensor_log("pi", HEADER, rows(100), boot=6, boot_id=BOOT_OLD)
    assert directory(rig) is None
    page = rig.page("/telemetry")
    assert "No sensor logs of this boot were found" in page and "no rows" in page
    rig.sensor_log("pi", HEADER, rows(100, 4900.0), boot=7)
    assert directory(rig).endswith("b00007")
    # A directory with a higher number but another boot's ID (a boot counter that was lost) is passed over.
    rig.sensor_log("pi", HEADER, rows(100), boot=9, boot_id=BOOT_OLD)
    assert directory(rig).endswith("b00007")


def test_logs_on_the_card_are_used_when_the_drive_has_none(rig):
    fallback = rig.tmp / "fallback" / "b00007"
    fallback.mkdir(parents=True)
    (fallback / ".boot_id").write_text(BOOT_NOW + "\n")
    (fallback / "pi_b00007_00001_20261120.csv").write_text(
        "time_utc,uptime_s,soc_temp_c\n" + "".join(f"x,{4990 + i}.000,61.5\n" for i in range(10)))
    assert "processor: 61.5" in rig.page("/telemetry")


def test_links_in_the_log_directory_are_not_followed(rig, tmp_path):
    real = rig.sensor_log("pi", HEADER, rows(10, 4990.0))
    os.rename(real, tmp_path / "outside.csv")
    os.symlink(tmp_path / "outside.csv", real)
    assert sensors.series(directory(rig), "pi", ["soc_temp_c"], 0.0, 240) == {"soc_temp_c": []}


# ---------------------------------------------------------------- the page

def test_the_page_plots_the_last_hours_and_says_how_old_the_newest_row_is(rig):
    rig.sensor_log("pi", HEADER, rows(4000, 1000.0))                    # up to uptime 4999; now is 5000
    rig.sensor_log("ola", ["amp_temp_c", "degC", "amp_current_a", "amp_voltage_v", "gps_Lat"],
                   [(4000.0 + i, [30.0 + i / 1000, 20.0, 0.17, 27.9, 378418248]) for i in range(900)])
    page = rig.page("/telemetry")
    assert page.count("<svg") == 9 + 1 and "Amplifier temperature (°C)" in page
    assert "newest row 1 s ago" in page and "newest row 101 s ago" in page          # pi, and the OLA that stopped
    assert "processor: 44" in page and "amplifier: 30.9" in page and "case: 20" in page
    assert "378418248" not in page
    assert "<script" not in page and "http://" not in page.replace("http://www.w3.org/2000/svg", "")
    assert "The last 6 h of this boot" in page


def test_latest_readings_are_unknown_when_the_telemetry_status_is_stale(rig):
    from web_rig import telemetry_status
    rig.write("telemetry", telemetry_status(), age=60.0)
    from radar_runner.web import pages
    page = rig.page("/telemetry").replace(pages.LOGO, "")       # the logo's coordinates are numbers too
    assert "unknown: status file stale" in page and "50.5" not in page and "31.5" not in page


def test_many_requests_build_the_plots_once(rig):
    rig.sensor_log("pi", HEADER, rows(100, 4900.0))
    for _ in range(20):
        rig.get("/telemetry")
    assert rig.app.built["telemetry"] == 1


# ---------------------------------------------------------------- the plot itself

def test_a_plot_has_one_axis_a_legend_and_escaped_texts():
    svg = plot.line_plot('<b>"T"</b>', [("a<i>", [(0.0, 1.0), (5.0, 3.0)]), ("b", [(1.0, 2.0)]), ("third", [(1, 1)])],
                         0.0, 10.0, x_ticks=[(0.0, "<now>")], note="<n>")
    assert "<b>" not in svg and "<i>" not in svg and "<now>" not in svg and "<n>" not in svg
    assert svg.count("<polyline") == 2 and "third" not in svg           # at most two series
    assert "a&lt;i&gt;: 3" in svg and "b: 2" in svg
    for x, y in re.findall(r"([\d.]+),([\d.]+)", " ".join(re.findall(r'points="([^"]*)"', svg))):
        assert plot.LEFT <= float(x) <= plot.RIGHT and plot.TOP <= float(y) <= plot.BOTTOM


def test_a_gap_in_the_rows_is_a_gap_in_the_line_and_no_rows_says_so():
    svg = plot.line_plot("t", [("a", [(0.0, 1.0), (1.0, 1.0), (50.0, 2.0), (51.0, 2.0)])], 0.0, 60.0, gap=5.0)
    assert svg.count("<polyline") == 2
    assert "no rows" in plot.line_plot("t", [("a", [])], 0.0, 1.0)
    assert "no rows" in plot.line_plot("t", [("a", [(5.0, float("1e9"))])], 0.0, 1.0)      # outside the time shown


def test_a_quiet_reading_does_not_fill_the_plot_with_its_last_digit():
    svg = plot.line_plot("V", [("v", [(0.0, 27.874), (1.0, 27.896)])], 0.0, 1.0)
    labels = [float(v) for v in re.findall(r'text-anchor="end">([-\d.]+)<', svg)]
    assert len(set(labels)) == 3 and labels[2] - labels[0] > 0.5
