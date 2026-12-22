"""Measure local Docker builds and Django HTTP responses for ADM-117."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import math
import re
import statistics
import subprocess
import threading
import time
from urllib.request import urlopen


PATHS = ("/", "/admin/login/", "/readyz")
MIB_PER_UNIT = {"B": 2**-20, "KiB": 2**-10, "MiB": 1, "GiB": 1024}
STATS_LINE = re.compile(r"([0-9.]+)%\s+([0-9.]+)([A-Za-z]+)\s+/")


@contextmanager
def docker_samples(container):
    rows = []
    received = threading.Event()
    command = ["docker", "stats", "--format", "{{.CPUPerc}} {{.MemUsage}}", container]
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as process:
        def read_samples():
            for line in process.stdout:
                # The CLI prepends terminal control codes in streaming mode.
                line = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", line)
                match = STATS_LINE.match(line)
                if match:
                    cpu, memory, unit = match.groups()
                    rows.append((float(cpu), float(memory) * MIB_PER_UNIT[unit]))
                    received.set()

        reader = threading.Thread(target=read_samples)
        reader.start()
        try:
            if not received.wait(5):
                raise RuntimeError(f"Docker Stats returned no samples for {container}")
            yield rows
            received.clear()
            received.wait(2)
        finally:
            process.terminate()
            reader.join()


def summarize_resources(rows):
    # The first Docker Stats CPU sample has no prior interval for comparison.
    samples = rows[1:] or rows
    if not samples:
        raise RuntimeError("Docker Stats returned no samples")
    return {
        "cpu_percent": round(statistics.mean(cpu for cpu, _ in samples), 2),
        "peak_mib": round(max(memory for _, memory in samples), 2),
        "samples": len(samples),
    }


def request(base_url, path):
    started = time.perf_counter()
    try:
        with urlopen(base_url + path, timeout=5) as response:
            response.read()
            ok = response.status == 200
    except OSError:
        ok = False
    return (time.perf_counter() - started) * 1000, ok


def benchmark_http(container, port):
    base_url = f"http://127.0.0.1:{port}"
    for path in PATHS * 4:
        if not request(base_url, path)[1]:
            raise RuntimeError(f"HTTP warm-up failed for {path}")

    for _ in range(3):
        with docker_samples(container) as idle:
            time.sleep(15)

        with ThreadPoolExecutor(max_workers=16) as pool, docker_samples(container) as loaded:
            started = time.perf_counter()
            pending = []
            for index in range(300):
                time.sleep(max(0, started + index / 20 - time.perf_counter()))
                pending.append(pool.submit(request, base_url, PATHS[index % len(PATHS)]))
            responses = [future.result() for future in pending]

        latencies = sorted(latency for latency, _ in responses)
        result = summarize_resources(loaded)
        result["p95_ms"] = round(latencies[math.ceil(0.95 * len(latencies)) - 1], 2)
        result["error_percent"] = round(100 * sum(not ok for _, ok in responses) / len(responses), 2)
        print(json.dumps({"idle": summarize_resources(idle), "load": result}), flush=True)


def benchmark_build(builder, container, context, tag, cold):
    command = ["docker", "buildx", "build", "--builder", builder, "--load", "--progress=plain", "-t", tag]
    if cold:
        command.append("--no-cache")
    with docker_samples(container) as rows:
        started = time.perf_counter()
        subprocess.run([*command, context], check=True)
        elapsed = time.perf_counter() - started
    print(json.dumps({"elapsed_s": round(elapsed, 2), **summarize_resources(rows)}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    http = commands.add_parser("http", help="Run the same load three times against a ready container")
    http.add_argument("container")
    http.add_argument("port", type=int)
    build = commands.add_parser("build", help="Build and measure a running docker-container builder")
    build.add_argument("builder")
    build.add_argument("container", help="BuildKit container name from docker ps")
    build.add_argument("context")
    build.add_argument("tag")
    build.add_argument("--cold", action="store_true", help="Pass --no-cache to BuildKit")
    args = parser.parse_args()
    if args.command == "http":
        benchmark_http(args.container, args.port)
    else:
        benchmark_build(args.builder, args.container, args.context, args.tag, args.cold)


if __name__ == "__main__":
    main()
