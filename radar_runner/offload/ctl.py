"""offloadctl: what has been offloaded, what is pending and what is in conflict.

    offloadctl status [--json]      the service's state, the link, and the totals with sizes
    offloadctl list [STATE ...]     every data file with its state and size, in upload order.
                                    STATE: pending, waiting, offloaded, conflict, changed (default: all)

    pending     complete and not in the record: it will be uploaded
    waiting     still being written (the current data file, the current sensor logs, a collection
                that has not ended)
    offloaded   in the record: the bucket reported the same size and MD5
    conflict    the bucket holds a different object under this name; nothing was overwritten
    changed     in the record, but the file here now has another size

Exit status: 0 done, 2 usage, 3 the offload service is not running.

Read only: it reads the data directories, the record and the service's status file, and
writes nothing. It reads the config for the paths only, never the secrets file, and never
contacts the bucket. The totals are counted from the drive and the record at the moment
of the call, so it also works while the service is stopped.
"""
import argparse
import json
import sys

from ..common import cli
from ..common import config as config_module
from ..common import status as status_files
from . import files, record as record_module
from .service import classify, record_path

NOT_RUNNING = 3
STATES = ("pending", "waiting", "offloaded", "conflict", "changed")


def size_text(n):
    """A size for people: 5.9 MB (decimal units, as df -H and the bucket's console show them)."""
    for unit, scale in (("TB", 1e12), ("GB", 1e9), ("MB", 1e6), ("kB", 1e3)):
        if n >= scale:
            return f"{n / scale:.1f} {unit}"
    return f"{n} B"


def _count(items):
    return f"{len(items)} files, {size_text(sum(f.size for f in items))}"


def look(config):
    """The data drive and the record as they are now: (groups in upload order, record, problems)."""
    cfg = config["offload"]
    rec_path = record_path(cfg)
    ok, conflicts, ignored, error = record_module.read(rec_path)
    record = argparse.Namespace(ok=ok, conflicts=conflicts, ignored=ignored, error=error, path=rec_path)
    found, problems = files.scan(cfg["data_root"], status_files.current_boot_id())
    order = cfg["order"] if cfg["order"] in (files.NEWEST, files.OLDEST) else files.NEWEST
    return classify(files.ordered(found, order), record, None, 0.0), record, problems


def format_status(s, read, groups, record, problems):
    running = read.ok and s.get("state") != "stopped"
    lines = ["service:    " + (f"{s.get('state')}" + (f" ({s['detail']})" if s.get("detail") else "") if running
                               else "stopped" if read.ok else f"not running ({read.state}: {read.error})")]
    if running:
        link = s.get("link") or {}
        up = {True: "up", False: "DOWN"}.get(link.get("up"), "not tried yet")
        lines.append(f"link:       {up}" + (f"; {link.get('failures_in_a_row')} failures in a row, next try in "
                                           f"{link.get('next_attempt_in_s')} s" if link.get("failures_in_a_row") else ""))
        lines.append(f"goes to:    <bucket>/{s.get('unit_path')}/, {s.get('order')} first, at most {s.get('bwlimit')}B/s"
                     + ("" if s.get("while_recording") else ", not while the radar records"))
        cur = s.get("current")
        if cur:
            lines.append(f"now:        {cur.get('step')} {cur.get('file')} ({size_text(cur.get('bytes') or 0)}) "
                         f"for {cur.get('for_s')} s")
        last = s.get("last_success")
        if last:
            rate = f", {last['bytes_per_s'] / 1e3:.0f} kB/s" if last.get("bytes_per_s") else ""
            lines.append(f"last file:  {last.get('file')} ({size_text(last.get('bytes') or 0)}{rate}) at "
                         f"{last.get('time_utc')}" + ("" if last.get("uploaded") else ", was in the bucket already"))
        err = s.get("last_error")
        if err:
            lines.append(f"last error: {err.get('time_utc')} {err.get('op')} {err.get('outcome')}: {err.get('text')}"
                         + (f" ({err['file']})" if err.get("file") else ""))
        ses = s.get("session") or {}
        lines.append(f"since start: {ses.get('uploaded_files')} files uploaded ({size_text(ses.get('uploaded_bytes') or 0)}), "
                     f"{ses.get('already_in_bucket_files')} found in the bucket, {ses.get('failed_runs')} failed tries")
        if s.get("stalled_for_s"):
            lines.append(f"no progress: for {s['stalled_for_s'] / 60:.0f} min with files pending and the bucket answering")
        if (s.get("link_log") or {}).get("error"):
            lines.append(f"link log:   NOT WRITTEN: {s['link_log']['error']}")
    lines.append("on the data drive now:")
    lines.append(f"  pending:    {_count(groups['pending'])}")
    lines.append(f"  waiting:    {_count(groups['waiting'])} (still being written)")
    lines.append(f"  offloaded:  {_count(groups['offloaded'])}")
    for state, label in (("conflict", "CONFLICT:"), ("changed", "CHANGED:")):
        if groups[state]:
            lines.append(f"  {label:11} {_count(groups[state])} (offloadctl list {state})")
    total = sum(size for size, _ in record.ok.values())
    lines.append(f"record:     {len(record.ok)} files, {size_text(total)} offloaded in all ({record.path})"
                 + (f"; {record.ignored} incomplete lines ignored" if record.ignored else "")
                 + (f"; ERROR {record.error}" if record.error else ""))
    for problem in problems:
        lines.append(f"ERROR:      {problem}")
    return "\n".join(lines)


def cmd_status(config, args):
    read = status_files.read_status(status_files.status_path("offload", config["paths"]["run_dir"]), 15.0)
    groups, record, problems = look(config)
    data = read.data or {}
    if args.json:
        print(json.dumps({"service": data, "service_status": read.state,
                          "drive": {k: {"files": len(v), "bytes": sum(f.size for f in v)} for k, v in groups.items()},
                          "record": {"path": record.path, "files": len(record.ok),
                                     "bytes": sum(size for size, _ in record.ok.values()),
                                     "ignored_lines": record.ignored, "error": record.error},
                          "problems": problems}, indent=1))
    else:
        print(format_status(data, read, groups, record, problems))
    return 0 if read.ok and data.get("state") != "stopped" else NOT_RUNNING


def cmd_list(config, args):
    groups, record, problems = look(config)
    wanted = args.states or STATES
    for f, state in ((f, state) for state in wanted for f in groups[state]):     # each group in upload order
        note = ""
        if state == "conflict":
            _, _, size, md5 = record.conflicts[f.rel]
            note = f"   (in the bucket: {size} bytes, md5 {md5})"
        elif state == "changed":
            note = f"   (offloaded with {record.ok[f.rel][0]} bytes)"
        print(f"{state:9} {f.size:>13} {f.rel}{note}")
    for state in wanted:
        print(f"# {state}: {_count(groups[state])}")
    for problem in problems + ([record.error] if record.error else []):
        print(f"# ERROR: {problem}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="offloadctl", description=__doc__.split("\n\n")[0])
    parser.add_argument("--local-config", default=config_module.LOCAL_FILE, help="per-unit config file")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("status")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("list")
    p.add_argument("states", nargs="*", metavar="STATE")
    args = parser.parse_args(argv)
    unknown = [x for x in getattr(args, "states", []) if x not in STATES]
    if unknown:
        parser.error(f"unknown state {unknown[0]!r}: one of {', '.join(STATES)}")
    config, _ = config_module.load(local_file=args.local_config, secrets_file=None)
    return {"status": cmd_status, "list": cmd_list}[args.command](config, args)


if __name__ == "__main__":
    cli.run(main)
