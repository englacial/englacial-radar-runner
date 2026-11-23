#!/usr/bin/python3
"""A stand-in for rclone that behaves like the bucket does for the restricted service account.

The "remote" is a directory. Only what the offload service uses is there:

    lsjson --files-only --hash ... DIR      the files of DIR with size and MD5; exit 3 if there is none
    lsjson --dirs-only ... DIR              the directories of DIR
    copyto --no-check-dest ... SRC DST      create DST; an existing DST is refused (403: no overwrite,
                                            no delete); an object appears only when all of it has arrived

Every run is appended to $FAKE_RCLONE_DIR/calls.jsonl (arguments and the RCLONE_* environment).
$FAKE_RCLONE_DIR/mode holds one word that changes the behaviour:

    ok          (or no file) as above
    offline     every run fails like rclone without a link
    refused     every run fails with the bucket's 403
    cut         an upload stops half way (exit 1, as with a dropped link); nothing appears
    hang        an upload writes $FAKE_RCLONE_DIR/hanging and then sleeps until it is killed
    corrupt     an upload stores other bytes than the file's
    vanish      an upload reports success and stores nothing
"""
import hashlib
import json
import os
import sys
import time

VALUE_FLAGS = {"--hash-type", "--contimeout", "--timeout", "--retries", "--low-level-retries", "--transfers",
               "--checkers", "--stats", "--bwlimit"}


def main():
    control = os.environ["FAKE_RCLONE_DIR"]
    argv = sys.argv[1:]
    with open(os.path.join(control, "calls.jsonl"), "a") as f:
        f.write(json.dumps({"argv": argv, "env": {k: v for k, v in os.environ.items() if k.startswith("RCLONE_")},
                            "nice": os.nice(0)}) + "\n")
    try:
        with open(os.path.join(control, "mode")) as f:
            mode = f.read().strip()
    except OSError:
        mode = "ok"
    flags, positional, i = set(), [], 1
    while i < len(argv):
        if argv[i] in VALUE_FLAGS:
            i += 1
        elif argv[i].startswith("--"):
            flags.add(argv[i])
        else:
            positional.append(argv[i])
        i += 1
    if mode == "offline":
        print('2026/11/23 12:00:00 ERROR : : error listing: Get "https://storage.googleapis.com/storage/v1/b/'
              'secret-bucket-name/o": dial tcp: lookup storage.googleapis.com: no such host', file=sys.stderr)
        return 1
    if mode == "refused":
        print("2026/11/23 12:00:00 ERROR : : error listing: googleapi: Error 403: uploader@some-project.iam."
              "gserviceaccount.com does not have storage.objects.list access to the Google Cloud Storage bucket. "
              "Permission 'storage.objects.list' denied on resource '//storage.googleapis.com/projects/_/buckets/"
              "secret-bucket-name' (or it may not exist)., forbidden", file=sys.stderr)
        return 1
    if argv[0] == "lsjson":
        directory = positional[0]
        if not os.path.isdir(directory):
            print("2026/11/23 12:00:00 ERROR : : error listing: directory not found", file=sys.stderr)
            return 3
        out = []
        for name in sorted(os.listdir(directory)):
            path = os.path.join(directory, name)
            if os.path.isdir(path):
                if "--files-only" not in flags:
                    out.append({"Path": name, "Name": name, "Size": -1, "IsDir": True})
            elif "--dirs-only" not in flags and not name.startswith(".upload-"):
                with open(path, "rb") as f:
                    md5 = hashlib.md5(f.read()).hexdigest()
                out.append({"Path": name, "Name": name, "Size": os.path.getsize(path), "IsDir": False,
                            "Hashes": {"md5": md5}})
        print(json.dumps(out))
        return 0
    if argv[0] == "copyto":
        src, dst = positional
        if "--no-check-dest" not in flags:
            print("2026/11/23 12:00:00 ERROR : Attempt 1/1 failed with 1 errors and: googleapi: Error 403: "
                  "does not have storage.objects.get access to the Google Cloud Storage object., forbidden",
                  file=sys.stderr)
            return 1
        if os.path.exists(dst):
            print("2026/11/23 12:00:00 ERROR : x: Failed to copy: googleapi: Error 403: does not have "
                  "storage.objects.delete access to the Google Cloud Storage object., forbidden", file=sys.stderr)
            return 1
        with open(src, "rb") as f:
            data = f.read()
        if mode == "hang":
            with open(os.path.join(control, "hanging"), "w") as f:
                f.write(str(os.getpid()))
            time.sleep(600)
            return 1
        if mode == "cut":
            print("2026/11/23 12:00:00 ERROR : x: Failed to copy: Post \"https://storage.googleapis.com/upload\": "
                  "write tcp 10.0.0.2:5555->142.250.0.1:443: write: broken pipe", file=sys.stderr)
            return 1
        if mode == "vanish":
            return 0
        if mode == "corrupt":
            data = data[:-1] + b"X" if data else b"X"
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        tmp = os.path.join(os.path.dirname(dst), f".upload-{os.getpid()}")
        with open(tmp, "wb") as f:
            f.write(data)
        os.rename(tmp, dst)
        return 0
    print(f"fake rclone: unknown command {argv[:1]}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
