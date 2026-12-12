#!/usr/bin/env python3
"""fetch-resume.py - download one big file in parallel, resumably.

Why this exists: the base image needs kali's `seclists` package, which is a
SINGLE 559 MB .deb. On the ~300 KB/s link this project is built over, a single
connection needs ~30 minutes and every dropped connection starts over. This
script splits the file into fixed chunks, fetches N of them at a time, and keeps
a state file next to the output, so an interrupted run continues where it
stopped. Standard library only (the project ships no pip dependencies).

    python3 fetch-resume.py URL DEST [--connections 8] [--chunk 8388608] [--sha256 HEX]

DEST.state holds the chunk bookkeeping; DEST itself is preallocated to the full
size and filled chunk by chunk, so a partial DEST is never mistaken for a
complete download. With --sha256 (apt's --print-uris gives it for free) a DEST
left over from an earlier build is reused instead of downloaded again.
"""

import argparse
import hashlib
import json
import os
import queue
import sys
import threading
import time
import urllib.error
import urllib.request

USER_AGENT = "sapper-build/1.0"


def _open(url, start=None, end=None, timeout=90):
    request = urllib.request.Request(url)
    request.add_header("User-Agent", USER_AGENT)
    if start is not None:
        request.add_header("Range", "bytes=%d-%d" % (start, end))
    return urllib.request.urlopen(request, timeout=timeout)


def probe(url):
    """Return (size, ranged). size is None when the server hides it."""
    try:
        with _open(url, 0, 0) as response:
            if response.status == 206:
                content_range = response.headers.get("Content-Range", "")
                total = content_range.rsplit("/", 1)[-1].strip()
                return (int(total) if total.isdigit() else None), True
    except urllib.error.HTTPError as error:
        if error.code not in (416, 501):
            raise
    with _open(url) as response:
        length = response.headers.get("Content-Length")
        return (int(length) if length and length.isdigit() else None), False


def load_state(path, url, size):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            state = json.load(handle)
    except (OSError, ValueError):
        return {"url": url, "size": size, "done": []}
    if state.get("url") != url or state.get("size") != size:
        return {"url": url, "size": size, "done": []}
    state["done"] = list(dict.fromkeys(state.get("done", [])))
    return state


def save_state(path, state):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(state, handle)
    os.replace(tmp, path)


def download_single(url, dest):
    tmp = dest + ".part"
    with _open(url) as response, open(tmp, "wb") as handle:
        while True:
            block = response.read(1 << 20)
            if not block:
                break
            handle.write(block)
    os.replace(tmp, dest)


def work(url, dest, size, chunk_total, state, state_path, connections, retries):
    total_chunks = (size + chunk_total - 1) // chunk_total
    todo = [index for index in range(total_chunks) if index not in state["done"]]
    print("fetch-resume: %d/%d chunks pending (%d bytes total)"
          % (len(todo), total_chunks, size), flush=True)
    if not todo:
        return

    lock = threading.Lock()
    pending = queue.Queue()
    for index in todo:
        pending.put(index)
    failures = []
    stop = threading.Event()

    def worker():
        handle = open(dest, "r+b")
        while not stop.is_set():
            try:
                index = pending.get_nowait()
            except queue.Empty:
                handle.close()
                return
            start = index * chunk_total
            end = min(start + chunk_total, size) - 1
            for attempt in range(1, retries + 1):
                try:
                    with _open(url, start, end) as response:
                        data = response.read()
                    if len(data) != end - start + 1:
                        raise IOError("short read: %d of %d bytes"
                                      % (len(data), end - start + 1))
                    handle.seek(start)
                    handle.write(data)
                    handle.flush()
                    with lock:
                        state["done"].append(index)
                        save_state(state_path, state)
                    break
                except Exception as error:  # noqa: BLE001 - retry any transport error
                    if attempt == retries:
                        failures.append("chunk %d: %s" % (index, error))
                        with lock:
                            stop.set()
                        pending.put(index)
                        break
                    time.sleep(min(30, 2 * attempt))
        handle.close()

    threads = [threading.Thread(target=worker, daemon=True)
               for _ in range(max(1, min(connections, len(todo))))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    if failures:
        print("fetch-resume: FAILED - %s" % failures[0], file=sys.stderr, flush=True)
        print("fetch-resume: %d/%d chunks complete; rerun to continue"
              % (len(state["done"]), total_chunks), file=sys.stderr, flush=True)
        raise SystemExit(1)


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def main(argv=None):
    parser = argparse.ArgumentParser(description="resumable parallel download")
    parser.add_argument("url")
    parser.add_argument("dest")
    parser.add_argument("--connections", type=int, default=8)
    parser.add_argument("--chunk", type=int, default=8 << 20)
    parser.add_argument("--retries", type=int, default=6)
    parser.add_argument("--sha256", default="")
    args = parser.parse_args(argv)

    size, ranged = probe(args.url)
    if size is None or not ranged:
        print("fetch-resume: server offers no range support - single connection",
              flush=True)
        download_single(args.url, args.dest)
        return 0

    # An earlier build already fetched this exact file: keep it, do not pay for
    # 559 MB twice.
    if args.sha256 and os.path.exists(args.dest) and os.path.getsize(args.dest) == size:
        if sha256_of(args.dest) == args.sha256.lower():
            print("fetch-resume: %s already present and verified - skipping"
                  % args.dest, flush=True)
            return 0
        print("fetch-resume: cached copy does not match --sha256, refetching",
              flush=True)

    state_path = args.dest + ".state"
    state = load_state(state_path, args.url, size)
    if state["done"]:
        print("fetch-resume: resuming, %d chunk(s) already on disk"
              % len(state["done"]), flush=True)

    directory = os.path.dirname(args.dest)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(args.dest, "r+b" if os.path.exists(args.dest) else "wb") as handle:
        handle.truncate(size)

    work(args.url, args.dest, size, args.chunk, state, state_path,
         args.connections, args.retries)

    total_chunks = (size + args.chunk - 1) // args.chunk
    if len(state["done"]) < total_chunks:
        print("fetch-resume: incomplete (%d/%d chunks)"
              % (len(state["done"]), total_chunks), file=sys.stderr)
        return 1
    if args.sha256:
        actual = sha256_of(args.dest)
        if actual != args.sha256.lower():
            print("fetch-resume: sha256 mismatch (got %s, expected %s)"
                  % (actual, args.sha256), file=sys.stderr)
            return 1
    try:
        os.remove(state_path)
    except OSError:
        pass
    print("fetch-resume: done, %d bytes -> %s" % (size, args.dest), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
