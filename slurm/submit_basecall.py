#!/usr/bin/env python3
"""Stage POD5 files and submit a finite Dorado run to SID Slurm."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Sequence


LOGGER = logging.getLogger("nanopore.slurm")
DEFAULT_MODEL = "dna_r10.4.1_e8.2_400bps_fast@v5.2.0"
ACTIVE_STATES = {
    "CONFIGURING",
    "PENDING",
    "REQUEUED",
    "RESIZING",
    "RUNNING",
    "SUSPENDED",
}
SUCCESSFUL_STATE = "COMPLETED"
TERMINAL_STATES = {
    "BOOT_FAIL",
    "CANCELLED",
    "DEADLINE",
    "FAILED",
    "NODE_FAIL",
    "OUT_OF_MEMORY",
    "PREEMPTED",
    "REVOKED",
    "SPECIAL_EXIT",
    "TIMEOUT",
}
SBATCH_RESOURCE_PATTERN = re.compile(r"^[A-Za-z0-9._:+/-]+$")
SBATCH_TIME_PATTERN = re.compile(r"^(?:\d+-)?\d+:[0-5]\d:[0-5]\d$")
SBATCH_MEMORY_PATTERN = re.compile(r"^[1-9]\d*[KMGT]?$", re.IGNORECASE)


class JobFailedError(RuntimeError):
    """Raised when Slurm reports a non-successful job state."""


class JobTimeoutError(TimeoutError):
    """Raised when the client stops waiting for a Slurm job."""


def positive_integer(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be an integer") from error
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return parsed


def parse_arguments(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--shared-root",
        type=Path,
        default=Path("/mnt/koziollab"),
        help="Shared filesystem root visible to the submit host and compute nodes",
    )
    parser.add_argument(
        "--local-input-dir",
        type=Path,
        help="Local source directory containing POD5 files (required by default)",
    )
    input_options = parser.add_mutually_exclusive_group()
    input_options.add_argument(
        "--copy-input",
        dest="copy_input",
        action="store_true",
        default=True,
        help="Copy POD5 files from --local-input-dir to --input-dir (default)",
    )
    input_options.add_argument(
        "--no-copy-input",
        dest="copy_input",
        action="store_false",
        help="Use POD5 files already staged in --input-dir",
    )
    parser.add_argument(
        "--input-dir",
        type=Path,
        required=True,
        help="Input destination on the shared filesystem",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        required=True,
        help="New or empty output directory on the shared filesystem",
    )
    parser.add_argument(
        "--completion-marker",
        type=Path,
        default=Path(".upload-complete"),
        help="Relative marker created after staging or required with --no-copy-input",
    )
    parser.add_argument(
        "--barcode-kit",
        required=True,
        help="ONT barcode kit passed to Dorado",
    )
    parser.add_argument(
        "--conda-prefix",
        type=Path,
        required=True,
        help="Conda environment prefix created by setup_environment.sh",
    )
    parser.add_argument(
        "--model",
        default=os.environ.get("DORADO_MODEL", DEFAULT_MODEL),
        help="Installed Dorado model name or path inside the Conda environment",
    )
    parser.add_argument(
        "--device",
        default=os.environ.get("DORADO_DEVICE", "cuda:all"),
        help="Dorado device selector; no automatic CPU fallback is attempted",
    )
    parser.add_argument(
        "--basecall-script",
        type=Path,
        help="Override the basecall.py copied into the shared job directory",
    )
    parser.add_argument(
        "--job-name",
        help="Slurm job name; defaults to a stable name derived from output-dir",
    )
    parser.add_argument(
        "--partition",
        default="gpu",
        help="Slurm partition (SID quickstart documents 'gpu')",
    )
    parser.add_argument(
        "--gpu-count",
        type=positive_integer,
        default=1,
        help="GPUs requested with Slurm --gres=gpu:N",
    )
    parser.add_argument(
        "--cpus-per-task",
        type=positive_integer,
        default=8,
        help="CPUs requested; SID GPU example uses 8",
    )
    parser.add_argument(
        "--memory",
        default="64G",
        help="Memory request passed to Slurm --mem; SID GPU example uses 64G",
    )
    parser.add_argument(
        "--time-limit",
        default="04:00:00",
        help="Slurm wall-time limit in HH:MM:SS or D-HH:MM:SS",
    )
    parser.add_argument("--account", help="Optional Slurm account/allocation")
    parser.add_argument("--qos", help="Optional Slurm QoS")
    parser.add_argument(
        "--miniforge-module",
        default="miniforge/1.0",
        help="Environment module loaded inside the Slurm job",
    )
    parser.add_argument(
        "--module-init",
        type=Path,
        default=Path("/usr/share/lmod/lmod/init/bash"),
        help="Lmod initialization script documented by SID",
    )
    parser.add_argument(
        "--poll-seconds",
        type=positive_integer,
        default=30,
        help="Slurm status polling interval",
    )
    parser.add_argument(
        "--timeout-hours",
        type=positive_integer,
        default=72,
        help="How long the client waits; timeout does not cancel the Slurm job",
    )
    retrieval_options = parser.add_mutually_exclusive_group()
    retrieval_options.add_argument(
        "--local-output-dir",
        type=Path,
        help="Exact local directory for FASTQ and metadata",
    )
    retrieval_options.add_argument(
        "--rsync-output-target",
        help="Optional SSH/rsync destination such as user@host:/path/to/run",
    )
    parser.add_argument(
        "--no-retrieve",
        action="store_true",
        help="Leave results on shared storage instead of copying them after success",
    )
    parser.add_argument(
        "--submit-only",
        action="store_true",
        help="Submit or resume the job and exit without monitoring",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the generated Slurm script without staging files or submitting",
    )
    parser.add_argument(
        "--log-level",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        default=os.environ.get("LOG_LEVEL", "INFO").upper(),
    )
    return parser.parse_args(argv)


def ensure_below(*, path: Path, root: Path, description: str) -> Path:
    resolved = path.expanduser().resolve()
    if resolved == root or root not in resolved.parents:
        raise ValueError(f"{description} must be below shared root {root}: {resolved}")
    return resolved


def pod5_files_in(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    files = sorted(
        path
        for path in directory.rglob("*")
        if path.is_file() and path.suffix.lower() == ".pod5"
    )
    if any(path.is_symlink() for path in files):
        raise ValueError(f"POD5 files must not be symlinks: {directory}")
    return files


def file_inventory(directory: Path, files: Sequence[Path]) -> list[tuple[str, int, int]]:
    return [
        (
            path.relative_to(directory).as_posix(),
            path.stat().st_size,
            path.stat().st_mtime_ns,
        )
        for path in files
    ]


def inventory_fingerprint(inventory: Sequence[tuple[str, int, int]]) -> str:
    payload = json.dumps(inventory, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def stage_pod5_files(
    *,
    source_directory: Path,
    destination_directory: Path,
    marker_relative: Path,
    source_files: Sequence[Path],
) -> None:
    destination_directory.mkdir(parents=True, exist_ok=True)
    marker_path = destination_directory / marker_relative
    marker_resolved = marker_path.resolve(strict=False)
    if (
        marker_resolved == destination_directory
        or destination_directory not in marker_resolved.parents
    ):
        raise ValueError("Completion marker must resolve inside the input directory")
    if marker_path.is_dir():
        raise IsADirectoryError(f"Completion marker path is a directory: {marker_path}")
    marker_path.unlink(missing_ok=True)

    initial_stats = {path: path.stat() for path in source_files}
    expected_names = {
        path.relative_to(source_directory).as_posix()
        for path in source_files
    }
    existing_names = {
        path.relative_to(destination_directory).as_posix()
        for path in pod5_files_in(destination_directory)
    }
    unexpected_names = existing_names - expected_names
    if unexpected_names:
        raise FileExistsError(
            "Shared input directory contains POD5 files not present in the "
            "source: " + ", ".join(sorted(unexpected_names)[:5])
        )

    for source_file in source_files:
        relative_path = source_file.relative_to(source_directory)
        destination_file = destination_directory / relative_path
        destination_file.parent.mkdir(parents=True, exist_ok=True)
        resolved_parent = destination_file.parent.resolve()
        if (
            resolved_parent != destination_directory
            and destination_directory not in resolved_parent.parents
        ):
            raise ValueError(f"Destination path escapes input directory: {destination_file}")
        if destination_file.is_symlink():
            raise ValueError(f"POD5 destination must not be a symlink: {destination_file}")

        source_stat = initial_stats[source_file]
        if destination_file.is_file():
            destination_stat = destination_file.stat()
            if (
                source_stat.st_size == destination_stat.st_size
                and source_stat.st_mtime_ns == destination_stat.st_mtime_ns
            ):
                continue

        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{destination_file.name}.partial-",
            dir=destination_file.parent,
        )
        os.close(descriptor)
        temporary_file = Path(temporary_name)
        try:
            shutil.copy2(source_file, temporary_file)
            source_after = source_file.stat()
            copied_stat = temporary_file.stat()
            if (
                source_stat.st_size != source_after.st_size
                or source_stat.st_mtime_ns != source_after.st_mtime_ns
                or copied_stat.st_size != source_after.st_size
            ):
                raise RuntimeError(f"POD5 source changed or copied incompletely: {source_file}")
            os.replace(temporary_file, destination_file)
        finally:
            temporary_file.unlink(missing_ok=True)

    destination_files = pod5_files_in(destination_directory)
    source_inventory = file_inventory(source_directory, source_files)
    destination_inventory = file_inventory(destination_directory, destination_files)
    current_source_files = pod5_files_in(source_directory)
    source_is_stable = (
        set(current_source_files) == set(source_files)
        and all(
            path.stat().st_size == initial_stats[path].st_size
            and path.stat().st_mtime_ns == initial_stats[path].st_mtime_ns
            for path in source_files
        )
    )
    if not source_is_stable or [
        item[:2] for item in destination_inventory
    ] != [item[:2] for item in source_inventory]:
        raise RuntimeError(
            "POD5 transfer verification failed: source changed or destination "
            "inventory differs"
        )

    marker_path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_marker_name = tempfile.mkstemp(
        prefix=f".{marker_path.name}.partial-",
        dir=marker_path.parent,
        text=True,
    )
    temporary_marker = Path(temporary_marker_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(f"pod5_file_count={len(source_files)}\n")
            handle.write(f"source={source_directory}\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_marker, marker_path)
    finally:
        temporary_marker.unlink(missing_ok=True)


def make_job_name(*, output_directory: Path, requested_name: str | None) -> str:
    if requested_name:
        name = requested_name.lower()
        if len(name) > 64 or not re.fullmatch(r"[a-z0-9](?:[a-z0-9_-]*[a-z0-9])?", name):
            raise ValueError("Job name must be 1-64 DNS-like lowercase characters")
        return name

    slug = re.sub(r"[^a-z0-9]+", "-", output_directory.name.lower()).strip("-")
    slug = slug or "run"
    digest = hashlib.sha256(str(output_directory).encode("utf-8")).hexdigest()[:8]
    return f"np-bc-{slug[:40].strip('-')}-{digest}"


def make_request_signature(
    *,
    args: argparse.Namespace,
    job_name: str,
    input_fingerprint: str,
    input_subpath: str,
    output_subpath: str,
    basecall_script: Path,
) -> str:
    request = {
        "job_name": job_name,
        "input_fingerprint": input_fingerprint,
        "input_subpath": input_subpath,
        "output_subpath": output_subpath,
        "basecall_script_sha256": hashlib.sha256(
            basecall_script.read_bytes()
        ).hexdigest(),
        "conda_prefix": str(args.conda_prefix.expanduser().resolve()),
        "model": args.model,
        "device": args.device,
        "barcode_kit": args.barcode_kit,
        "partition": args.partition,
        "gpu_count": args.gpu_count,
        "cpus_per_task": args.cpus_per_task,
        "memory": args.memory,
        "time_limit": args.time_limit,
        "account": args.account,
        "qos": args.qos,
        "module_init": str(args.module_init),
        "miniforge_module": args.miniforge_module,
        "completion_marker": str(args.completion_marker),
    }
    encoded = json.dumps(request, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def validate_request(args: argparse.Namespace) -> dict[str, Any]:
    if not SBATCH_TIME_PATTERN.fullmatch(args.time_limit):
        raise ValueError("Time limit must be HH:MM:SS or D-HH:MM:SS")
    if not SBATCH_MEMORY_PATTERN.fullmatch(args.memory):
        raise ValueError(f"Invalid Slurm memory request: {args.memory!r}")
    for value, name in (
        (args.partition, "partition"),
        (args.memory, "memory"),
        (args.miniforge_module, "Miniforge module"),
        (str(args.conda_prefix), "Conda prefix"),
    ):
        if not value or not SBATCH_RESOURCE_PATTERN.fullmatch(value):
            raise ValueError(f"Invalid Slurm {name}: {value!r}")
    for value, name in ((args.account, "account"), (args.qos, "QoS")):
        if value is not None and not SBATCH_RESOURCE_PATTERN.fullmatch(value):
            raise ValueError(f"Invalid Slurm {name}: {value!r}")
    if args.no_retrieve and (
        args.local_output_dir is not None or args.rsync_output_target is not None
    ):
        raise ValueError("--no-retrieve cannot be combined with a result destination")

    shared_root = args.shared_root.expanduser().resolve(strict=True)
    if not shared_root.is_dir():
        raise NotADirectoryError(f"Shared root is not a directory: {shared_root}")
    input_directory = ensure_below(
        path=args.input_dir,
        root=shared_root,
        description="Input directory",
    )
    output_directory = ensure_below(
        path=args.output_dir,
        root=shared_root,
        description="Output directory",
    )
    if (
        input_directory == output_directory
        or input_directory in output_directory.parents
        or output_directory in input_directory.parents
    ):
        raise ValueError("Input and output directories must be separate")
    if output_directory.exists() and not output_directory.is_dir():
        raise NotADirectoryError(f"Output path is not a directory: {output_directory}")

    marker_relative = args.completion_marker
    if (
        marker_relative.is_absolute()
        or not marker_relative.parts
        or ".." in marker_relative.parts
        or marker_relative.suffix.lower() == ".pod5"
    ):
        raise ValueError("Completion marker must be a relative non-POD5 path")

    if args.copy_input:
        if args.local_input_dir is None:
            raise ValueError("--local-input-dir is required unless --no-copy-input is used")
        source_directory = args.local_input_dir.expanduser().resolve(strict=True)
        if not source_directory.is_dir():
            raise NotADirectoryError(f"Local POD5 source is not a directory: {source_directory}")
        if (
            source_directory == input_directory
            or source_directory in input_directory.parents
            or input_directory in source_directory.parents
        ):
            raise ValueError(
                "Local source and shared input destination must not overlap; "
                "use --no-copy-input if files are already staged"
            )
        inventory_directory = source_directory
        input_files = pod5_files_in(source_directory)
        if not input_files:
            raise FileNotFoundError(f"No POD5 files found under {source_directory}")
        input_fingerprint = inventory_fingerprint(file_inventory(source_directory, input_files))
    else:
        if args.local_input_dir is not None:
            raise ValueError("--local-input-dir cannot be used with --no-copy-input")
        if not input_directory.is_dir():
            raise NotADirectoryError(f"Staged input directory does not exist: {input_directory}")
        marker = input_directory / marker_relative
        if not marker.is_file():
            raise FileNotFoundError(f"Input completion marker does not exist: {marker}")
        inventory_directory = input_directory
        input_files = pod5_files_in(input_directory)
        if not input_files:
            raise FileNotFoundError(f"No POD5 files found under {input_directory}")
        input_fingerprint = inventory_fingerprint(file_inventory(input_directory, input_files))

    conda_prefix = args.conda_prefix.expanduser().resolve(strict=True)
    if not conda_prefix.is_dir():
        raise NotADirectoryError(f"Conda environment prefix is not a directory: {conda_prefix}")
    basecall_script = (
        args.basecall_script.expanduser().resolve(strict=True)
        if args.basecall_script
        else Path(__file__).resolve().with_name("basecall.py")
    )
    if not basecall_script.is_file():
        raise FileNotFoundError(f"Basecalling entrypoint not found: {basecall_script}")

    output_is_empty = (
        not output_directory.exists()
        or not any(output_directory.iterdir())
    )
    return {
        "shared_root": shared_root,
        "input_directory": input_directory,
        "output_directory": output_directory,
        "input_files": input_files,
        "inventory_directory": inventory_directory,
        "input_fingerprint": input_fingerprint,
        "basecall_script": basecall_script,
        "conda_prefix": conda_prefix,
        "output_is_empty": output_is_empty,
        "input_subpath": input_directory.relative_to(shared_root).as_posix(),
        "output_subpath": output_directory.relative_to(shared_root).as_posix(),
    }


def build_sbatch_script(
    *,
    args: argparse.Namespace,
    job_name: str,
    input_directory: Path,
    output_directory: Path,
    conda_prefix: Path,
    basecall_script: Path,
    support_directory: Path,
) -> str:
    log_path = support_directory / "slurm-%j.out"
    if any(character.isspace() for character in str(log_path)):
        raise ValueError(
            "Slurm log directory must not contain whitespace: "
            f"{support_directory}"
        )
    lines = [
        "#!/usr/bin/env bash",
        f"#SBATCH --job-name={job_name}",
        f"#SBATCH --partition={args.partition}",
        f"#SBATCH --gres=gpu:{args.gpu_count}",
        f"#SBATCH --cpus-per-task={args.cpus_per_task}",
        f"#SBATCH --mem={args.memory}",
        f"#SBATCH --time={args.time_limit}",
        f"#SBATCH --output={log_path}",
        f"#SBATCH --error={support_directory / 'slurm-%j.err'}",
    ]
    if args.account:
        lines.append(f"#SBATCH --account={args.account}")
    if args.qos:
        lines.append(f"#SBATCH --qos={args.qos}")

    lines.extend(
        [
            "set -euo pipefail",
            f"source {shlex.quote(str(args.module_init))}",
            f"module load {shlex.quote(args.miniforge_module)}",
            'source "$(conda info --base)/etc/profile.d/conda.sh"',
            f"conda activate {shlex.quote(str(conda_prefix))}",
            (
                'export DORADO_MODELS_DIRECTORY="$CONDA_PREFIX/models"'
            ),
            (
                'export LD_LIBRARY_PATH="$CONDA_PREFIX/opt/ont/dorado/current/lib:'
                '$CONDA_PREFIX/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"'
            ),
            "python "
            + shlex.quote(str(basecall_script))
            + " --input-dir "
            + shlex.quote(str(input_directory))
            + " --output-dir "
            + shlex.quote(str(output_directory))
            + " --barcode-kit "
            + shlex.quote(args.barcode_kit)
            + " --model "
            + shlex.quote(args.model)
            + " --device "
            + shlex.quote(args.device),
            "",
        ]
    )
    return "\n".join(lines)


def write_text_atomically(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.partial-",
        dir=path.parent,
        text=True,
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


def submit_or_resume(
    *,
    script_path: Path,
    state_path: Path,
    signature: str,
    job_name: str,
    output_is_empty: bool,
) -> tuple[str, bool]:
    if state_path.is_file():
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if state.get("signature") != signature or state.get("job_name") != job_name:
            raise FileExistsError(
                f"Slurm submission state conflicts with this request: {state_path}. "
                "Use a new --output-dir or --job-name."
            )
        LOGGER.info("Resuming monitoring of Slurm job %s", state["job_id"])
        return str(state["job_id"]), False

    if not output_is_empty:
        raise FileExistsError(
            "Output directory is non-empty and has no matching submission state; "
            "choose a new output directory or inspect the existing results."
        )

    result = subprocess.run(
        ["sbatch", "--parsable", str(script_path)],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(
            "sbatch failed: {}".format(result.stderr.strip() or result.stdout.strip())
        )
    job_id = result.stdout.strip().split(";", 1)[0]
    if not job_id.isdigit():
        raise RuntimeError(f"sbatch returned an unexpected job ID: {result.stdout!r}")
    state = {
        "job_id": job_id,
        "job_name": job_name,
        "signature": signature,
        "submitted_at": time.time(),
        "script": str(script_path),
    }
    write_text_atomically(state_path, json.dumps(state, indent=2) + "\n")
    LOGGER.info("Submitted Slurm job %s", job_id)
    return job_id, True


def query_job_status(job_id: str) -> tuple[str, str] | None:
    queue_result = subprocess.run(
        ["squeue", "--noheader", "--jobs", job_id, "--format=%T"],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if queue_result.returncode != 0:
        raise RuntimeError(f"squeue failed: {queue_result.stderr.strip()}")
    queue_state = queue_result.stdout.strip().splitlines()
    if queue_state:
        return queue_state[0].strip().upper(), ""

    accounting_result = subprocess.run(
        [
            "sacct",
            "--noheader",
            "--parsable2",
            "--jobs",
            job_id,
            "--format=JobIDRaw,State,ExitCode",
        ],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if accounting_result.returncode != 0:
        raise RuntimeError(f"sacct failed: {accounting_result.stderr.strip()}")
    for line in accounting_result.stdout.splitlines():
        fields = line.strip().split("|")
        if len(fields) >= 3 and fields[0] == job_id:
            state = fields[1].split("+", 1)[0].split()[0].strip().upper()
            return state, fields[2].strip()
    return None


def monitor_job(
    *,
    job_id: str,
    poll_seconds: int,
    timeout_hours: int,
) -> None:
    deadline = time.monotonic() + timeout_hours * 3600
    last_state: str | None = None
    while True:
        status = query_job_status(job_id)
        if status is not None:
            state, exit_code = status
            if state != last_state:
                LOGGER.info("Slurm job %s state: %s %s", job_id, state, exit_code)
                last_state = state
            if state == SUCCESSFUL_STATE:
                if not exit_code or exit_code == "0:0":
                    LOGGER.info("Slurm job %s completed successfully", job_id)
                    return
                raise JobFailedError(
                    f"Slurm job {job_id} state is COMPLETED but exit code is {exit_code}"
                )
            if state in TERMINAL_STATES:
                raise JobFailedError(
                    f"Slurm job {job_id} ended in state {state} "
                    f"with exit code {exit_code or 'unknown'}"
                )
            if state not in ACTIVE_STATES and state not in {"COMPLETING", "STAGE_OUT"}:
                LOGGER.warning("Unrecognized Slurm job state %s; continuing to poll", state)

        if time.monotonic() >= deadline:
            raise JobTimeoutError(
                f"Stopped waiting after {timeout_hours} hours. Slurm job {job_id} "
                "may still be running; it was not cancelled."
            )
        time.sleep(poll_seconds)


def print_job_logs(*, support_directory: Path, job_id: str) -> None:
    for suffix in ("out", "err"):
        log_path = support_directory / f"slurm-{job_id}.{suffix}"
        if not log_path.is_file():
            LOGGER.warning("Slurm %s log is not present yet: %s", suffix, log_path)
            continue
        try:
            lines = log_path.read_text(
                encoding="utf-8",
                errors="replace",
            ).splitlines()
        except OSError as error:
            LOGGER.warning("Could not read Slurm log %s: %s", log_path, error)
            continue
        if lines:
            print("\n".join(lines[-100:]))
        LOGGER.info("Complete Slurm %s log: %s", suffix, log_path)


def is_remote_rsync_destination(value: str) -> bool:
    return ":" in value and not value.startswith("/")


def retrieve_results(*, output_directory: Path, destination: str) -> str:
    if is_remote_rsync_destination(destination):
        remote_target = destination.rstrip("/") + "/"
        result = subprocess.run(
            [
                "rsync",
                "--archive",
                "--",
                f"{output_directory}/",
                remote_target,
            ],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        if result.returncode != 0:
            raise RuntimeError(
                "rsync failed: {}".format(result.stderr.strip() or result.stdout.strip())
            )
        return remote_target

    result_directory = Path(destination).expanduser().resolve()
    if (
        result_directory == output_directory
        or result_directory in output_directory.parents
        or output_directory in result_directory.parents
    ):
        raise ValueError("Retrieval destination must not overlap shared output")
    if result_directory.exists():
        if not result_directory.is_dir():
            raise NotADirectoryError(
                f"Retrieval destination is not a directory: {result_directory}"
            )
        if any(result_directory.iterdir()):
            raise FileExistsError(
                f"Retrieval destination is not empty: {result_directory}"
            )
    else:
        result_directory.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(
        output_directory,
        result_directory,
        dirs_exist_ok=True,
        symlinks=True,
    )
    return str(result_directory)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_arguments(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)s %(message)s",
    )

    try:
        request = validate_request(args)
        job_name = make_job_name(
            output_directory=request["output_directory"],
            requested_name=args.job_name,
        )
        support_directory = request["output_directory"].parent / f".{job_name}.slurm"
        script_copy = support_directory / "basecall.py"
        state_path = support_directory / "submission.json"
        script_content = build_sbatch_script(
            args=args,
            job_name=job_name,
            input_directory=request["input_directory"],
            output_directory=request["output_directory"],
            conda_prefix=request["conda_prefix"],
            basecall_script=script_copy,
            support_directory=support_directory,
        )
        if args.dry_run:
            print(script_content, end="")
            return 0

        signature = make_request_signature(
            args=args,
            job_name=job_name,
            input_fingerprint=request["input_fingerprint"],
            input_subpath=request["input_subpath"],
            output_subpath=request["output_subpath"],
            basecall_script=request["basecall_script"],
        )
        if state_path.is_file():
            saved_state = json.loads(state_path.read_text(encoding="utf-8"))
            if (
                saved_state.get("signature") != signature
                or saved_state.get("job_name") != job_name
            ):
                raise FileExistsError(
                    f"Slurm submission state conflicts with this request: {state_path}. "
                    "Use a new --output-dir or --job-name."
                )
            input_fingerprint = request["input_fingerprint"]
        else:
            if not request["output_is_empty"]:
                raise FileExistsError(
                    "Output directory is non-empty and has no matching submission "
                    "state; choose a new output directory or inspect the existing results."
                )
        if args.copy_input and not state_path.is_file():
            stage_pod5_files(
                source_directory=args.local_input_dir.expanduser().resolve(strict=True),
                destination_directory=request["input_directory"],
                marker_relative=args.completion_marker,
                source_files=request["input_files"],
            )
            staged_files = pod5_files_in(request["input_directory"])
            input_fingerprint = inventory_fingerprint(
                file_inventory(request["input_directory"], staged_files)
            )
            signature = make_request_signature(
                args=args,
                job_name=job_name,
                input_fingerprint=input_fingerprint,
                input_subpath=request["input_subpath"],
                output_subpath=request["output_subpath"],
                basecall_script=request["basecall_script"],
            )
        elif not args.copy_input:
            input_fingerprint = request["input_fingerprint"]

        if not request["output_directory"].exists():
            request["output_directory"].mkdir(parents=True)

        support_directory.mkdir(parents=True, exist_ok=True)
        if not script_copy.exists():
            shutil.copy2(request["basecall_script"], script_copy)
        script_path = support_directory / "job.sbatch"
        write_text_atomically(script_path, script_content)
        job_id, _ = submit_or_resume(
            script_path=script_path,
            state_path=state_path,
            signature=signature,
            job_name=job_name,
            output_is_empty=request["output_is_empty"],
        )
        if args.submit_only:
            print(f"Slurm job {job_id} submitted or already exists as {job_name}")
            return 0

        try:
            monitor_job(
                job_id=job_id,
                poll_seconds=args.poll_seconds,
                timeout_hours=args.timeout_hours,
            )
        except JobFailedError:
            print_job_logs(support_directory=support_directory, job_id=job_id)
            raise

        print_job_logs(support_directory=support_directory, job_id=job_id)
        if not args.no_retrieve:
            if args.rsync_output_target:
                destination_argument = args.rsync_output_target
            elif args.local_output_dir:
                destination_argument = str(args.local_output_dir)
            else:
                destination_argument = str(
                    Path.cwd() / "nanopore-results" / job_name
                )
            destination = retrieve_results(
                output_directory=request["output_directory"],
                destination=destination_argument,
            )
            LOGGER.info("Retrieved results to %s", destination)
        else:
            LOGGER.info("Persistent results are available at %s", request["output_directory"])
    except KeyboardInterrupt:
        LOGGER.warning(
            "Interrupted locally; the Slurm job was not cancelled. "
            "Use scancel <job-id> to cancel it."
        )
        return 130
    except (
        FileExistsError,
        FileNotFoundError,
        IsADirectoryError,
        JobFailedError,
        JobTimeoutError,
        NotADirectoryError,
        PermissionError,
        RuntimeError,
        subprocess.SubprocessError,
        TypeError,
        ValueError,
    ) as error:
        LOGGER.error("%s", error)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
