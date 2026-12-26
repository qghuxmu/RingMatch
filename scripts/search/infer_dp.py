#!/usr/bin/env python3
"""Independent search processes, one model replica per GPU group."""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

from ringmatch.evaluation import summarize_search_file, write_summary
from ringmatch.runtime import Progress, log, prepare_output, resolve_model, rows


def gpu_groups(gpus: str | None, tensor_parallel_size: int, num_workers: int | None) -> list[list[str]]:
    if tensor_parallel_size < 1 or (num_workers is not None and num_workers < 1):
        raise ValueError("TP size and num-workers must be positive")
    visible = os.environ.get("CUDA_VISIBLE_DEVICES")
    if gpus is None:
        gpus = visible
    if gpus is None:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=index", "--format=csv,noheader"],
            check=True,
            capture_output=True,
            text=True,
        )
        gpus = ",".join(result.stdout.split())
    devices = [device.strip() for device in gpus.split(",") if device.strip()]
    if not devices or any(device in ("-1", "none", "void") for device in devices):
        raise ValueError("No GPUs selected; set CUDA_VISIBLE_DEVICES or --gpus")
    if len(set(devices)) != len(devices):
        raise ValueError("GPU IDs must not repeat")
    if visible is not None:
        allowed = {device.strip() for device in visible.split(",") if device.strip()}
        if not set(devices).issubset(allowed):
            raise ValueError("--gpus must use IDs from CUDA_VISIBLE_DEVICES (not renumbered IDs)")
    workers = num_workers if num_workers is not None else len(devices) // tensor_parallel_size
    if workers < 1 or workers * tensor_parallel_size > len(devices):
        raise ValueError("Not enough selected GPUs for num-workers × tensor-parallel-size")
    if num_workers is None and len(devices) % tensor_parallel_size:
        raise ValueError("GPU count must be divisible by TP size, or set --num-workers explicitly")
    return [devices[i * tensor_parallel_size : (i + 1) * tensor_parallel_size] for i in range(workers)]


def stop_workers(workers: list[dict]) -> None:
    def send(process, sig):
        if os.name == "posix":
            try:
                os.killpg(process.pid, sig)
            except ProcessLookupError:
                pass
        elif process.poll() is None:
            process.terminate() if sig == signal.SIGTERM else process.kill()

    # Include exited leaders: a failed worker may still have vLLM descendants.
    for worker in workers:
        send(worker["process"], signal.SIGTERM)
    deadline = time.monotonic() + 5
    for worker in workers:
        try:
            worker["process"].wait(timeout=max(0.01, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            pass
    for worker in workers:
        send(worker["process"], signal.SIGKILL)
        worker["process"].wait()


def merge_shards(workers: list[dict], merged: Path) -> None:
    """Contiguous shards in worker order preserve every original record, including failures."""
    identity = ("city", "grid_size", "panorama", "aerial", "x", "y")
    with merged.open("w", encoding="utf-8") as output:
        for worker in workers:
            with worker["input"].open(encoding="utf-8") as handle:
                expected = [json.loads(line) for line in handle if line.strip()]
            with worker["output"].open(encoding="utf-8") as handle:
                actual = [json.loads(line) for line in handle if line.strip()]
            if len(expected) != len(actual):
                raise RuntimeError(f"Worker {worker['rank']}: missing or extra output records")
            for source, record in zip(expected, actual):
                if any(source[key] != record[key] for key in identity):
                    raise RuntimeError(f"Worker {worker['rank']}: output order or record identity changed")
                if "id" in source and str(source["id"]) != str(record["id"]):
                    raise RuntimeError(f"Worker {worker['rank']}: output ID changed")
                output.write(json.dumps(record) + "\n")


def run_parallel(args, worker_script: Path | None = None) -> dict:
    groups = gpu_groups(args.gpus, args.tensor_parallel_size, args.num_workers)
    if args.limit < 0 or args.max_new_tokens < 1 or not 0 < args.gpu_memory_utilization <= 1:
        raise ValueError("Invalid limit, max-new-tokens or gpu-memory-utilization")
    project_root = Path(__file__).resolve().parents[2]
    worker_script = worker_script or project_root / "scripts/search/infer.py"
    prepare_output(args.manifest, args.output, args.limit)
    args.model = resolve_model(args.model, args.offline)
    selected = list(rows(args.manifest, args.limit))
    groups = groups[: len(selected)]  # Never initialize an empty model worker.
    args.output.parent.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="search-dp-", dir=args.output.parent)).resolve()
    log(
        f"Search | {len(selected)} cases | replicas={len(groups)} | TP={args.tensor_parallel_size} "
        f"| logs and shards {run_dir}"
    )
    plan = dict(
        manifest=str(args.manifest.resolve()),
        model=args.model,
        config=str(args.config.resolve()),
        selected=len(selected),
        groups=groups,
        tensor_parallel_size=args.tensor_parallel_size,
        seed=args.seed,
        max_new_tokens=args.max_new_tokens,
        gpu_memory_utilization=args.gpu_memory_utilization,
    )
    (run_dir / "run.json").write_text(json.dumps(plan, indent=2), encoding="utf-8")
    workers = []
    with ExitStack() as stack:
        try:
            for rank, group in enumerate(groups):
                start = rank * len(selected) // len(groups)
                end = (rank + 1) * len(selected) // len(groups)
                shard = run_dir / f"input-{rank:02d}.jsonl"
                shard.write_text(
                    "".join(json.dumps(row) + "\n" for row in selected[start:end]), encoding="utf-8"
                )
                output = run_dir / f"output-{rank:02d}.jsonl"
                status = run_dir / f"progress-{rank:02d}.json"
                log_path = run_dir / f"worker-{rank:02d}.log"
                worker_log = stack.enter_context(log_path.open("w", encoding="utf-8"))
                command = [
                    sys.executable,
                    "-u",
                    str(worker_script),
                    "--config",
                    str(args.config.resolve()),
                    "--manifest",
                    str(shard),
                    "--model",
                    args.model,
                    "--output",
                    str(output),
                    "--tensor-parallel-size",
                    str(args.tensor_parallel_size),
                    "--max-new-tokens",
                    str(args.max_new_tokens),
                    "--gpu-memory-utilization",
                    str(args.gpu_memory_utilization),
                    "--seed",
                    str(args.seed),
                    "--progress-file",
                    str(status),
                    "--no-progress",
                ]
                if args.offline:
                    command.append("--offline")
                env = os.environ.copy()
                env["CUDA_VISIBLE_DEVICES"] = ",".join(group)
                env["PYTHONPATH"] = str(project_root) + os.pathsep + env.get("PYTHONPATH", "")
                process = subprocess.Popen(
                    command,
                    env=env,
                    stdout=worker_log,
                    stderr=subprocess.STDOUT,
                    start_new_session=os.name == "posix",
                )
                workers.append(
                    dict(
                        rank=rank,
                        process=process,
                        input=shard,
                        output=output,
                        status=status,
                        log=log_path,
                        total=end - start,
                        group=group,
                    )
                )
            total_bar = stack.enter_context(Progress("All search cases", len(selected), not args.no_progress))
            bars = [
                stack.enter_context(
                    Progress(
                        f"W{w['rank']} GPU {','.join(w['group'])}",
                        w["total"],
                        not args.no_progress,
                        position=w["rank"] + 1,
                    )
                )
                for w in workers
            ]
            while True:
                completed = 0
                for worker, bar in zip(workers, bars):
                    code = worker["process"].poll()
                    if code is not None and code != 0:
                        tail = "\n".join(
                            worker["log"].read_text(encoding="utf-8", errors="replace").splitlines()[-20:]
                        )
                        raise RuntimeError(
                            f"Worker {worker['rank']} exited {code}. Log: {worker['log']}\n{tail}"
                        )
                    try:
                        state = json.loads(worker["status"].read_text(encoding="utf-8"))
                    except FileNotFoundError:
                        state = dict(phase="starting", completed=0)
                    count = state["completed"]
                    detail = state["phase"]
                    if "scale" in state:
                        detail = (
                            f"sample {state['sample']} | {state['scale']:g} m "
                            f"L{state['level']}/{state['levels']} node {state['node']}/{state['nodes']}"
                        )
                    bar.update(count, detail)
                    completed += count
                total_bar.update(completed)
                if all(worker["process"].poll() is not None for worker in workers):
                    break
                time.sleep(0.5)
            # Re-read exit codes after the last poll: workers may finish during a refresh.
            for worker in workers:
                if worker["process"].returncode != 0:
                    raise RuntimeError(f"Worker {worker['rank']} failed. Log: {worker['log']}")
            merged = run_dir / "merged.jsonl"
            merge_shards(workers, merged)
            summary = summarize_search_file(merged)
            sampling = dict(requested=0, valid=0, rejected=0)
            for worker in workers:
                report = json.loads(Path(str(worker["output"]) + ".summary.json").read_text())
                for key in sampling:
                    sampling[key] += report["sampling"][key]
            summary["sampling"] = sampling
            for worker, bar in zip(workers, bars):
                bar.update(worker["total"], "done")
            total_bar.update(len(selected))
            merged.replace(args.output)
            write_summary(args.output, summary)
            return summary
        except BaseException:
            stop_workers(workers)
            print(
                f"DP stopped; partial shards and logs retained in {run_dir}. No partial merge published.",
                file=sys.stderr,
            )
            raise


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Data-parallel search; each worker owns a GPU group and an independent model."
    )
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--gpus", help="CUDA device IDs or UUIDs; default CUDA_VISIBLE_DEVICES, otherwise nvidia-smi."
    )
    parser.add_argument("--num-workers", type=int, help="Default: selected GPU count / TP size.")
    parser.add_argument(
        "--tensor-parallel-size", type=int, default=1, help="GPU count per model replica, not replica count."
    )
    parser.add_argument(
        "--limit", type=int, default=0, help="Global first N samples, not N per worker; 0 means all."
    )
    parser.add_argument("--max-new-tokens", type=int, default=2048)
    parser.add_argument("--gpu-memory-utilization", type=float, default=0.9)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--no-progress", action="store_true")
    args = parser.parse_args()
    try:
        run_parallel(args)
    except ValueError as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
