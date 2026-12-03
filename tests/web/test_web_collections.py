"""The collections pages: the newest ones only, odd and hostile names, damaged collection.json,
paths that try to leave the collections, and the preview images."""
import json
import os
import time

import pytest

from web_rig import BOOT_NOW, HOSTILE, Rig, manager_status
from radar_runner.web import colls, files

C1 = "b00007_s001_20261120T000000Z"
C2 = "b00007_s002_20261120T010000Z"
C3 = "b00008_s001_20261121T000000Z"
PNG = b"\x89PNG\r\n\x1a\n" + b"pixels" * 10 + b"\x00\x00\x00\x00IEND\xaeB`\x82"
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><text>trace</text></svg>\n'


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    r.fresh()
    return r


def preview(rig, name, **parts):
    d = rig.data / "previews" / name
    d.mkdir(parents=True, exist_ok=True)
    for file_name, content in parts.items():
        (d / file_name.replace("_", ".", 1)).write_bytes(content)
    return d


# ---------------------------------------------------------------- the list

def test_the_list_is_newest_first_with_start_length_end_flags_and_size(rig):
    rig.collection(C1, files={"rx_samps.bin.0": b"x" * 5000})
    rig.collection(C2, {"flags": ["no_pps_time"], "end": {"how": "failed", "reason": "radar exited", "uptime_s": 150.0}})
    rig.collection(C3, {"trigger": "gps", "timing": {"time_base": "pps"}})
    page = rig.page("/collections")
    assert page.index(C3) < page.index(C2) < page.index(C1)
    assert "The newest 3 of 3 collections." in page
    rows = {r["name"]: r for r in rig.app._collections(rig.app.status())["collections"]}
    assert rows[C1]["start"] == "2026-11-20T00:00:00Z" and rows[C1]["duration"] == "10 min"
    assert rows[C1]["ended"] == "stopped: stop by command" and rows[C1]["size"].endswith("kB")
    assert rows[C2]["ended"] == "failed: radar exited" and rows[C2]["flags"] == ["no_pps_time"]
    assert rows[C3]["trigger"] == "gps" and rows[C3]["time_base"] == "pps"
    assert rows[C1]["offloaded"] == "no offload record"


def test_in_progress_and_cut_off_are_told_apart(rig):
    rig.collection(C1, {"end": None})                                   # an earlier boot: cut off
    rig.collection(C3, {"end": None, "boot_id": BOOT_NOW})
    rig.fresh(manager=manager_status(state="running", radar={"active": True, "collection": C3}))
    rows = {r["name"]: r for r in rig.app._collections(rig.app.status())["collections"]}
    assert rows[C3]["ended"] == "in progress" and rows[C1]["ended"].startswith("cut off")
    # Without a manager to say so, a collection of this boot without an end is not called either.
    os.unlink(rig.run_dir / "manager.json")
    rig.app._cache.clear()
    rows = {r["name"]: r for r in rig.app._collections(rig.app.status())["collections"]}
    assert rows[C3]["ended"] == "no end recorded (in progress, or cut off)"


def test_thousands_of_collections_only_the_newest_are_read(rig, monkeypatch):
    for boot in range(1, 31):
        for seq in range(1, 101):
            rig.collection(f"b{boot:05d}_s{seq:03d}_20261120T000000Z", meta=False)
    newest = [f"b00030_s{seq:03d}_20261120T000000Z" for seq in range(100, 50, -1)]
    for name in newest:
        rig.collection(name)
    read = []
    real = files.read_json
    monkeypatch.setattr(files, "read_json", lambda d, n, *a: read.append(os.path.basename(d)) or real(d, n, *a))
    started = time.monotonic()
    page = rig.page("/collections")
    assert time.monotonic() - started < 5.0
    assert "The newest 50 of 3000 collections." in page
    assert read == newest[:1] + newest                   # 50 files read, not 3000; one more for "last run"
    assert page.count('<a href="/collections/b') == 50 and "b00030_s050_" not in page


def test_many_requests_build_the_list_once(rig):
    rig.collection(C1)
    for _ in range(50):
        assert rig.get("/collections")[0] == 200
    assert rig.app.built["collections"] == 1
    rig.clock.advance(11.0)
    rig.get("/collections")
    assert rig.app.built["collections"] == 2


@pytest.mark.parametrize("content", [b"", b"{", b'{"name": "x", "end": {"how": "stop', b"[]", b"\xff\x00", b"null",
                                     b"{" * 300000])
def test_a_damaged_collection_json_is_unreadable_not_an_error(rig, content):
    rig.collection(C1, raw_meta=content)
    rig.collection(C2)
    page = rig.page("/collections")
    assert C1 in page and "collection.json unreadable" in page and "stopped: stop by command" in page
    page = rig.page(f"/collections/{C1}")
    assert "collection.json: unreadable" in page and "Traceback" not in page


def test_a_missing_collection_json_and_fields_of_other_types(rig):
    rig.collection(C1, meta=False)
    rig.collection(C2, {"end": "yes", "flags": "abc", "created": [1], "recording_started": 5, "timing": "x",
                        "trigger": {"a": 1}})
    page = rig.page("/collections")
    assert "collection.json missing" in page and C2 in page


def test_no_collections_directory_says_so(rig):
    os.rmdir(rig.data / "collections")
    assert "no collections directory (is the data drive mounted?)" in rig.page("/collections")
    assert rig.get(f"/collections/{C1}")[0] == 404


def test_a_data_drive_that_is_not_mounted_says_so(tmp_path):
    rig = Rig(tmp_path, data_mount=str(tmp_path / "data"))        # a directory, not a mount point
    rig.collection(C1)
    assert "the data drive is not mounted" in rig.page("/collections")
    assert rig.get(f"/collections/{C1}")[0] == 404


def test_the_offload_state_comes_from_the_end_of_the_record(rig):
    # files in a subdirectory are offloaded and counted on both sides (seen 2026-12-03: "at least 22 of 11 files")
    rig.collection(C1, files={"rx_samps.bin.0": b"x", "rx_samps.bin.1": b"y", "turn_on_check/result.json": b"{}"})
    rig.collection(C2)
    (rig.data / "offload").mkdir()
    md5 = "0" * 32
    lines = [f"2026-11-20T00:00:00Z ok 2 collections/{C1}/turn_on_check/result.json md5:{md5}",
             f"2026-11-20T00:00:00Z ok 1 collections/{C1}/rx_samps.bin.0 md5:{md5}",
             f"2026-11-20T00:00:01Z ok 1 collections/{C1}/rx_samps.bin.0 md5:{md5}",        # twice: counted once
             f"2026-11-20T00:00:02Z ok 9 collections/{C1}/collection.json md5:{md5}",
             f"2026-11-20T00:00:03Z conflict 9 collections/{C2}/collection.json md5:{md5} remote:1,md5:{md5}",
             f"2026-11-20T00:00:04Z ok 9 telemetry/b00007/x.csv md5:{md5}", "garbage", ""]
    (rig.data / "offload" / "offloaded.txt").write_text("\n".join(lines) + f"\n2026 ok 1 collections/{C2}/torn")
    rows = {r["name"]: r for r in rig.app._collections(rig.app.status())["collections"]}
    assert rows[C1]["offloaded"] == "at least 3 of 4 files" and rows[C2]["offloaded"] == "at least 0 of 1 files"


def test_a_huge_offload_record_is_read_from_its_end_only(rig, monkeypatch):
    rig.collection(C1)
    (rig.data / "offload").mkdir()
    with open(rig.data / "offload" / "offloaded.txt", "wb") as f:
        f.truncate(3 << 30)                                             # 3 GB, sparse
        f.seek(0, 2)
        f.write(f"\n2026 ok 1 collections/{C1}/collection.json md5:{'0' * 32}\n".encode())
    asked = []
    real = files.read_fd
    monkeypatch.setattr(files, "read_fd", lambda fd, n, offset=0: asked.append(n) or real(fd, n, offset))
    assert colls.offloaded(str(rig.data), [C1]) == {C1: 1}
    assert asked == [colls.RECORD_TAIL]


# ---------------------------------------------------------------- one collection

def test_the_page_of_a_collection_shows_collection_json_and_the_files(rig):
    rig.collection(C1, {"note": "hello"}, {"rx_samps.bin.0": b"x" * 3000, "turn_on_check/result.json": b"{}"})
    page = rig.page(f"/collections/{C1}")
    assert "&quot;note&quot;: &quot;hello&quot;" in page and "rx_samps.bin.0" in page and "3.0 kB" in page
    assert "turn_on_check/" in page and "Previews are off" in page


def test_hostile_file_names_and_collection_json_values_are_escaped(rig):
    name = HOSTILE.replace("/", "_")
    rig.collection(C1, {"trigger": HOSTILE, "flags": [HOSTILE], "end": {"how": HOSTILE, "reason": HOSTILE},
                        "created": {"time_utc": HOSTILE}, HOSTILE: HOSTILE}, {name: b"x"})
    preview(rig, C1, echogram_png=PNG)
    (rig.data / "previews" / C1 / "preview.json").write_text(json.dumps({"problem": HOSTILE, HOSTILE: HOSTILE}))
    for path in ("/collections", f"/collections/{C1}"):
        page = rig.page(path)
        assert "<script>alert" not in page and "<img src=x" not in page and "onerror=alert(1)>" not in page
    assert "&lt;script&gt;" in rig.page(f"/collections/{C1}")


@pytest.mark.parametrize("path", [
    "/collections/..", "/collections/../", "/collections/../../etc/passwd", "/collections/%2e%2e",
    "/collections/%2e%2e%2f%2e%2e%2fetc%2fpasswd", f"/collections/{C1}/..", f"/collections/{C1}/../{C1}",
    f"/collections/{C1}/collection.json", f"/collections/{C1}/rx_samps.bin.0", f"/collections/{C1}/../../../etc/passwd",
    f"/collections/{C1}/echogram.png/../../x", f"/collections/{C1}%00", f"/collections/{C1}\x00", f"/collections/{C1}/",
    f"/collections//{C1}", "/collections/b00007_s001_", "/collections/b00007_s001_2026.x", "/collections/b00007_s001_a-b",
    "/collections/" + "b00007_s001_" + "a" * 500, "/collections/notacollection", "/collections/B00007_S001_x",
    f"/collections/{C1}/echogram.png.", f"/collections/{C1}/ECHOGRAM.PNG", f"/collections/{C1}/trace.svg/",
    "//etc/passwd", "/etc/passwd", "/../", "/.", "/index.html", "/api", "/api/status.json/", "/api/../etc/passwd",
    "/collections\\..\\x", "/COLLECTIONS", "/telemetry/x", "/%", "/\udcff", "", "*", "http://example.test/",
])
def test_paths_that_are_not_one_of_the_pages_are_not_found(rig, path):
    rig.collection(C1, files={"rx_samps.bin.0": b"SECRETDATA"})
    preview(rig, C1, echogram_png=PNG)
    code, body = rig.get(path)
    assert code in (404, 414) and "SECRETDATA" not in body and "root:" not in body


def test_the_query_part_is_ignored(rig):
    rig.collection(C1)
    assert rig.get("/?x=../../etc/passwd")[0] == 200 and rig.get(f"/collections/{C1}?a=b#c")[0] == 200


def test_links_are_never_followed(rig, tmp_path):
    outside = tmp_path / "outside"
    (outside / C3).mkdir(parents=True)
    (outside / C3 / "collection.json").write_text('{"note": "OUTSIDE"}')
    (outside / "secret.json").write_text('{"note": "OUTSIDE"}')
    # A collection that is a link, a collection.json that is a link, and preview files that are links.
    os.symlink(outside / C3, rig.data / "collections" / C3)
    rig.collection(C1, meta=False)
    os.symlink(outside / "secret.json", rig.data / "collections" / C1 / "collection.json")
    d = preview(rig, C1)
    (outside / "echogram.png").write_bytes(PNG)
    os.symlink(outside / "echogram.png", d / "echogram.png")
    os.symlink(outside / "secret.json", d / "preview.json")
    page = rig.page("/collections")
    assert C3 not in page and "OUTSIDE" not in page and "collection.json missing" in page
    assert rig.get(f"/collections/{C3}")[0] == 404
    assert "OUTSIDE" not in rig.page(f"/collections/{C1}")
    assert rig.get(f"/collections/{C1}/echogram.png")[0] == 404
    # The previews directory itself as a link to a collection's directory: nothing is served from it.
    os.rename(d, tmp_path / "moved")
    os.symlink(outside, rig.data / "previews" / C1)
    assert rig.get(f"/collections/{C1}/echogram.png")[0] == 404


def test_a_fifo_or_a_directory_in_place_of_a_file_does_not_hang_or_break(rig):
    d = rig.collection(C1, meta=False)
    os.mkfifo(d / "collection.json")
    os.mkdir(rig.data / "collections" / C2)
    os.mkdir(rig.data / "collections" / C2 / "collection.json")
    started = time.monotonic()
    page = rig.page("/collections")
    assert time.monotonic() - started < 2.0 and page.count("collection.json missing") == 2


def test_a_collection_with_very_many_files_is_listed_up_to_a_limit(rig):
    d = rig.collection(C1)
    for i in range(colls.FILES_SHOWN + 50):
        (d / f"rx_samps.bin.{i}").write_bytes(b"")
    page = rig.page(f"/collections/{C1}")
    assert "More files than are listed." in page and page.count("rx_samps.bin.") == colls.FILES_SHOWN - 1


# ---------------------------------------------------------------- preview images

def test_preview_images_are_shown_and_served_when_they_are_whole(rig):
    rig.collection(C1)
    preview(rig, C1, echogram_png=PNG, trace_svg=SVG)
    (rig.data / "previews" / C1 / "preview.json").write_text(json.dumps({"records_shown": 240, "final": True}))
    page = rig.page(f"/collections/{C1}")
    assert f'<img src="/collections/{C1}/echogram.png"' in page and f'<img src="/collections/{C1}/trace.svg"' in page
    assert "records_shown" in page and "240" in page and "Previews are off" not in page
    code, kind, body = rig.app.respond(f"/collections/{C1}/echogram.png")
    assert (code, kind, body) == (200, "image/png", PNG)
    code, kind, body = rig.app.respond(f"/collections/{C1}/trace.svg")
    assert (code, kind, body) == (200, "image/svg+xml", SVG)


def test_a_collection_without_data_says_why_it_has_no_preview(rig):
    rig.collection(C1)
    d = preview(rig, C1)
    (d / "preview.json").write_text(json.dumps({"final": True, "problem": "no data <b>"}))
    page = rig.page(f"/collections/{C1}")
    assert "No preview: no data &lt;b&gt;." in page and "Previews are off" not in page


@pytest.mark.parametrize("name, content", [
    ("echogram_png", b""), ("echogram_png", PNG[:-5]), ("echogram_png", b"GIF89a" + PNG), ("echogram_png", SVG),
    ("trace_svg", b""), ("trace_svg", SVG[:-8]), ("trace_svg", b"<html>" + SVG),
    ("trace_svg", SVG.replace(b"<text>", b"<script>alert(1)</script><text>")),
    ("trace_svg", SVG.replace(b"<text>", b"<SCRIPT>alert(1)</SCRIPT><text>")),
    ("echogram_png", PNG[:8] + b"\x00" * colls.MAX_IMAGE + PNG[8:]),
])
def test_an_image_cut_short_by_a_power_cut_or_not_an_image_is_not_served(rig, name, content):
    rig.collection(C1)
    preview(rig, C1, **{name: content})
    file_name = name.replace("_", ".")
    assert rig.get(f"/collections/{C1}/{file_name}")[0] == 404
    assert f"{C1}/{file_name}" not in rig.page(f"/collections/{C1}")


def test_the_status_page_shows_the_preview_of_the_collection_in_progress(rig):
    rig.collection(C3, {"end": None, "boot_id": BOOT_NOW})
    rig.fresh(manager=manager_status(state="running", radar={"active": True, "collection": C3}))
    assert "Previews are off" in rig.page("/")
    rig.write("preview", {"state": "following", "detail": C3})
    assert "No preview of this collection (yet)." in rig.page("/")
    rig.write("preview", {"state": "disabled", "detail": "preview.enabled is false"})
    assert "Previews are off" in rig.page(f"/collections/{C3}")
    preview(rig, C3, echogram_png=PNG)
    assert f'<img src="/collections/{C3}/echogram.png"' in rig.page("/")
    # A collection name in the manager's status that is not one is not used as a path.
    rig.fresh(manager=manager_status(state="running", radar={"active": True, "collection": "../../etc"}))
    page = rig.page("/")
    assert "Preview of" not in page and "<img" not in page


def test_the_radar_card_names_the_enabled_triggers_and_dates_the_last_run(rig):
    rig.collection(C1)
    rig.collection(C3, {"end": None, "boot_id": BOOT_NOW})
    rig.fresh(manager=manager_status(state="running", radar={"active": True, "collection": C3}))
    rows = rig.app.status()["sections"]["Radar"]["rows"]
    assert rows["triggers enabled"] == "button, command" and "automatic start" not in rows
    # The collection in progress is not the last run: the one before it is.
    assert rows["last run"] == f"2026-11-20T00:00:00Z for 10 min, stopped: stop by command ({C1})"
    page = rig.page("/")
    assert "triggers enabled" in page and "for 10 min" in page


def test_the_disk_rows_give_the_size_of_each_drive_after_the_free_space(rig):
    rows = rig.app.status()["sections"]["System and disk"]["rows"]
    for key in ("data drive free", "SD card free"):
        free, total = rows[key].split(" / ")
        assert free.endswith(" GB") and total.endswith(" GB") and float(total.split()[0]) > 0
