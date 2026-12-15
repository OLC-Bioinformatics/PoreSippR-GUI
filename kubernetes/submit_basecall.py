#!/usr/bin/env python3
"""Submit and monitor a finite Dorado basecalling Kubernetes Job."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Sequence


LOGGER = logging.getLogger("nanopore.kubernetes")
DEFAULT_MODEL = "dna_r10.4.1_e8.2_400bps_fast@v5.2.0"
DEFAULT_GPU_RESOURCE = "nvidia.com/gpu"


class JobFailedError(RuntimeError):
    """Raised when Kubernetes reports that a Job failed."""


class JobTimeoutError(TimeoutError):
    """Raised when local monitoring times out while the Job may still run."""


def positive_integer(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be an integer") from error
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return parsed


def non_negative_integer(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be an integer") from error
    if parsed < 0:
        raise argparse.ArgumentTypeError("must not be negative")
    return parsed


def parse_arguments(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--namespace", required=True, help="Kubernetes namespace")
    parser.add_argument("--pvc", required=True, help="PVC backed by run storage")
    parser.add_argument(
        "--pvc-root",
        required=True,
        type=Path,
        help=(
            "Local path on this host that corresponds exactly to the root "
            "of the PVC"
        ),
    )
    parser.add_argument(
        "--input-dir",
        required=True,
        type=Path,
        help="POD5 destination directory on the PVC, visible below --pvc-root",
    )
    parser.add_argument(
        "--local-input-dir",
        type=Path,
        help="Local source directory containing POD5 files (required by default)",
    )
    input_copy_options = parser.add_mutually_exclusive_group()
    input_copy_options.add_argument(
        "--copy-input",
        dest="copy_input",
        action="store_true",
        default=True,
        help="Copy local POD5 files to --input-dir before submission (default)",
    )
    input_copy_options.add_argument(
        "--no-copy-input",
        dest="copy_input",
        action="store_false",
        help="Use POD5 files already present in --input-dir",
    )
    parser.add_argument(
        "--output-dir",
        required=True,
        type=Path,
        help="Empty persistent output directory, visible below --pvc-root",
    )
    parser.add_argument(
        "--barcode-kit",
        required=True,
        help="ONT barcode kit passed to Dorado",
    )
    parser.add_argument(
        "--image",
        required=True,
        help="Published container image tag or immutable digest",
    )
    parser.add_argument(
        "--job-name",
        help="DNS-compatible Job name; defaults to a name derived from output-dir",
    )
    parser.add_argument(
        "--completion-marker",
        type=Path,
        default=Path(".upload-complete"),
        help=(
            "Marker created after input copy; with --no-copy-input it must "
            "already exist inside --input-dir"
        ),
    )
    parser.add_argument(
        "--model",
        default=os.environ.get("DORADO_MODEL", DEFAULT_MODEL),
        help="Installed Dorado model name or path inside the image",
    )
    parser.add_argument(
        "--device",
        default=os.environ.get("DORADO_DEVICE", "cuda:all"),
        help="Dorado device selector; no automatic CPU fallback is attempted",
    )
    parser.add_argument(
        "--gpu-resource",
        default=DEFAULT_GPU_RESOURCE,
        help="Kubernetes extended resource name for GPUs",
    )
    parser.add_argument(
        "--gpu-count",
        type=positive_integer,
        default=1,
        help="Number of GPUs requested by the Job",
    )
    parser.add_argument(
        "--cpu-request",
        default="4",
        help="Initial CPU request; adjust to cluster policy and measurements",
    )
    parser.add_argument(
        "--cpu-limit",
        default="8",
        help="Initial CPU limit; adjust to cluster policy and measurements",
    )
    parser.add_argument(
        "--memory-request",
        default="16Gi",
        help="Initial memory request; adjust to cluster policy and measurements",
    )
    parser.add_argument(
        "--memory-limit",
        default="32Gi",
        help="Initial memory limit; adjust to cluster policy and measurements",
    )
    parser.add_argument(
        "--run-as-user",
        type=positive_integer,
        default=os.getuid(),
        help="Numeric UID used by the container; must have NFS permissions",
    )
    parser.add_argument(
        "--run-as-group",
        type=positive_integer,
        default=os.getgid(),
        help="Numeric GID used by the container; must have NFS permissions",
    )
    parser.add_argument(
        "--backoff-limit",
        type=non_negative_integer,
        default=0,
        help="Kubernetes retry count; zero avoids accidental repeat basecalls",
    )
    parser.add_argument(
        "--ttl-seconds-after-finished",
        type=positive_integer,
        default=604800,
        help="How long to retain the completed Job object (default seven days)",
    )
    parser.add_argument(
        "--poll-seconds",
        type=positive_integer,
        default=15,
        help="Local Job-status polling interval",
    )
    parser.add_argument(
        "--timeout-hours",
        type=positive_integer,
        default=72,
        help=(
            "How long this client waits; timeout does not cancel the "
            "Kubernetes Job"
        ),
    )
    retrieval_options = parser.add_mutually_exclusive_group()
    retrieval_options.add_argument(
        "--local-output-dir",
        type=Path,
        help=(
            "Exact local directory for retrieved FASTQ and metadata; defaults "
            "to ./nanopore-results/<job-name>"
        ),
    )
    retrieval_options.add_argument(
        "--rsync-output-target",
        help=(
            "Optional SSH/rsync destination such as user@host:/path; "
            "the destination directory must be writable"
        ),
    )
    parser.add_argument(
        "--no-retrieve",
        action="store_true",
        help="Leave results on the PVC instead of copying them after completion",
    )
    parser.add_argument(
        "--submit-only",
        action="store_true",
        help="Submit the Job and return without monitoring or retrieving",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate local paths and print the Kubernetes Job JSON without submitting",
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
        raise ValueError(f"{description} must be below the PVC root {root}: {resolved}")
    return resolved


def inspect_request(
    args: argparse.Namespace,
    *,
    create_output: bool = True,
) -> tuple[Path, Path, str, str, str, bool]:
    if args.run_as_user <= 0 or args.run_as_group <= 0:
        raise ValueError("Container UID and GID must be non-root numeric identities")
    if args.no_retrieve and (
        args.local_output_dir is not None or args.rsync_output_target is not None
    ):
        raise ValueError(
            "--no-retrieve cannot be combined with an output destination"
        )

    pvc_root = args.pvc_root.expanduser().resolve(strict=True)
    if not pvc_root.is_dir():
        raise NotADirectoryError(f"PVC root is not a directory: {pvc_root}")

    input_directory = ensure_below(
        path=args.input_dir,
        root=pvc_root,
        description="Input directory",
    )
    output_directory = args.output_dir.expanduser()
    if not output_directory.is_absolute():
        output_directory = Path.cwd() / output_directory
    output_directory = ensure_below(
        path=output_directory,
        root=pvc_root,
        description="Output directory",
    )
    if input_directory == output_directory or input_directory in output_directory.parents:
        raise ValueError("Output directory must not be inside the POD5 input directory")
    if output_directory in input_directory.parents:
        raise ValueError("Output directory must not contain the POD5 input directory")
    if output_directory.exists() and not output_directory.is_dir():
        raise NotADirectoryError(
            f"Output path exists but is not a directory: {output_directory}"
        )
    marker_relative = args.completion_marker
    if (
        marker_relative.is_absolute()
        or not marker_relative.parts
        or ".." in marker_relative.parts
        or marker_relative.suffix.lower() == ".pod5"
    ):
        raise ValueError(
            "Completion marker must be a relative non-POD5 path inside --input-dir"
        )

    if args.copy_input:
        if args.local_input_dir is None:
            raise ValueError(
                "--local-input-dir is required unless --no-copy-input is used"
            )
        source_directory = args.local_input_dir.expanduser().resolve(strict=True)
        if not source_directory.is_dir():
            raise NotADirectoryError(
                f"Local POD5 source is not a directory: {source_directory}"
            )
        if (
            source_directory == input_directory
            or source_directory in input_directory.parents
            or input_directory in source_directory.parents
        ):
            raise ValueError(
                "Local POD5 source and PVC input destination must not overlap; "
                "use --no-copy-input if the files are already staged"
            )
        source_files = pod5_files_in(source_directory)
        if not source_files:
            raise FileNotFoundError(
                f"No POD5 files found under local source {source_directory}"
            )
        if create_output:
            stage_pod5_files(
                source_directory=source_directory,
                destination_directory=input_directory,
                marker_relative=marker_relative,
                source_files=source_files,
            )
            pod5_files = pod5_files_in(input_directory)
            inventory_directory = input_directory
        else:
            pod5_files = source_files
            inventory_directory = source_directory
    else:
        if args.local_input_dir is not None:
            raise ValueError(
                "--local-input-dir cannot be used together with --no-copy-input"
            )
        if not input_directory.is_dir():
            raise NotADirectoryError(
                f"Staged POD5 input directory does not exist: {input_directory}"
            )
        marker = input_directory / marker_relative
        if not marker.is_file():
            raise FileNotFoundError(
                f"Input completion marker does not exist: {marker}"
            )
        pod5_files = pod5_files_in(input_directory)
        inventory_directory = input_directory

    if not pod5_files:
        raise FileNotFoundError(f"No POD5 files found under {input_directory}")

    input_subpath = input_directory.relative_to(pvc_root).as_posix()
    output_subpath = output_directory.relative_to(pvc_root).as_posix()
    if not output_directory.exists() and create_output:
        output_directory.mkdir(parents=True, exist_ok=True)
    output_is_empty = (
        not output_directory.exists()
        or not any(output_directory.iterdir())
    )
    file_manifest = [
        (
            path.relative_to(inventory_directory).as_posix(),
            path.stat().st_size,
            path.stat().st_mtime_ns,
        )
        for path in pod5_files
    ]
    input_fingerprint = hashlib.sha256(
        json.dumps(file_manifest, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    return (
        input_directory,
        output_directory,
        input_subpath,
        output_subpath,
        input_fingerprint,
        output_is_empty,
    )


def pod5_files_in(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    files = sorted(
        path
        for path in directory.rglob("*")
        if path.is_file() and path.suffix.lower() == ".pod5"
    )
    if any(path.is_symlink() for path in files):
        raise ValueError(f"POD5 source must not contain symlinked files: {directory}")
    return files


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
        marker_resolved != destination_directory
        and destination_directory not in marker_resolved.parents
    ):
        raise ValueError("Completion marker resolves outside the input directory")
    if marker_path.is_dir():
        raise IsADirectoryError(f"Completion marker path is a directory: {marker_path}")
    marker_path.unlink(missing_ok=True)

    source_relative_paths = {
        path.relative_to(source_directory).as_posix()
        for path in source_files
    }
    initial_source_stats = {
        path: path.stat()
        for path in source_files
    }
    existing_files = pod5_files_in(destination_directory)
    existing_relative_paths = {
        path.relative_to(destination_directory).as_posix()
        for path in existing_files
    }
    unexpected_files = existing_relative_paths - source_relative_paths
    if unexpected_files:
        raise FileExistsError(
            "PVC input directory contains POD5 files not present in the local "
            "source: " + ", ".join(sorted(unexpected_files)[:5])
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
            raise ValueError(
                f"POD5 destination path escapes the input directory: {destination_file}"
            )
        if destination_file.is_symlink():
            raise ValueError(
                f"POD5 destination must not be a symlink: {destination_file}"
            )

        source_stat = initial_source_stats[source_file]
        if destination_file.is_file():
            destination_stat = destination_file.stat()
            if (
                source_stat.st_size == destination_stat.st_size
                and source_stat.st_mtime_ns == destination_stat.st_mtime_ns
            ):
                continue

        file_descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{destination_file.name}.partial-",
            dir=destination_file.parent,
        )
        os.close(file_descriptor)
        temporary_file = Path(temporary_name)
        try:
            shutil.copy2(source_file, temporary_file)
            source_stat_after_copy = source_file.stat()
            copied_stat = temporary_file.stat()
            if (
                source_stat.st_size != source_stat_after_copy.st_size
                or source_stat.st_mtime_ns != source_stat_after_copy.st_mtime_ns
                or copied_stat.st_size != source_stat_after_copy.st_size
            ):
                raise RuntimeError(
                    f"POD5 file changed or copied incompletely: {source_file}"
                )
            os.replace(temporary_file, destination_file)
        finally:
            temporary_file.unlink(missing_ok=True)

    destination_files = pod5_files_in(destination_directory)
    destination_manifest = {
        path.relative_to(destination_directory).as_posix(): path.stat().st_size
        for path in destination_files
    }
    source_manifest = {
        path.relative_to(source_directory).as_posix(): path.stat().st_size
        for path in source_files
    }
    current_source_files = pod5_files_in(source_directory)
    source_is_stable = (
        set(current_source_files) == set(source_files)
        and all(
        path.stat().st_size == initial_source_stats[path].st_size
        and path.stat().st_mtime_ns == initial_source_stats[path].st_mtime_ns
        for path in source_files
        )
    )
    if not source_is_stable or destination_manifest != source_manifest:
        raise RuntimeError(
            "POD5 transfer verification failed: source changed or destination "
            "inventory does not match the local source"
        )

    marker_path.parent.mkdir(parents=True, exist_ok=True)
    marker_descriptor, temporary_marker_name = tempfile.mkstemp(
        prefix=f".{marker_path.name}.partial-",
        dir=marker_path.parent,
        text=True,
    )
    temporary_marker = Path(temporary_marker_name)
    try:
        with os.fdopen(marker_descriptor, "w", encoding="utf-8") as marker_handle:
            marker_handle.write(
                f"pod5_file_count={len(source_files)}\n"
                f"input_source={source_directory}\n"
            )
            marker_handle.flush()
            os.fsync(marker_handle.fileno())
        os.replace(temporary_marker, marker_path)
    finally:
        temporary_marker.unlink(missing_ok=True)


def make_job_name(*, output_directory: Path, requested_name: str | None) -> str:
    if requested_name:
        candidate = requested_name.lower()
        if len(candidate) > 63 or not re.fullmatch(
            r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?",
            candidate,
        ):
            raise ValueError(
                "Job name must be a DNS-compatible name of at most 63 characters"
            )
        return candidate

    slug = re.sub(
        r"[^a-z0-9]+",
        "-",
        output_directory.name.lower(),
    ).strip("-") or "run"
    suffix = hashlib.sha256(str(output_directory).encode("utf-8")).hexdigest()[:8]
    prefix = "np-bc-"
    slug = slug[: 63 - len(prefix) - len(suffix) - 1].strip("-") or "run"
    return f"{prefix}{slug}-{suffix}"


def build_job(
    *,
    args: argparse.Namespace,
    job_name: str,
    input_subpath: str,
    output_subpath: str,
    input_fingerprint: str,
) -> dict[str, Any]:
    container_args = [
        "--input-dir",
        "/input",
        "--output-dir",
        "/output",
        "--barcode-kit",
        args.barcode_kit,
        "--model",
        args.model,
        "--device",
        args.device,
    ]
    resources = {
        "requests": {
            "cpu": args.cpu_request,
            "memory": args.memory_request,
            args.gpu_resource: args.gpu_count,
        },
        "limits": {
            "cpu": args.cpu_limit,
            "memory": args.memory_limit,
            args.gpu_resource: args.gpu_count,
        },
    }
    request_identity = {
        "namespace": args.namespace,
        "pvc": args.pvc,
        "input_subpath": input_subpath,
        "output_subpath": output_subpath,
        "input_fingerprint": input_fingerprint,
        "image": args.image,
        "barcode_kit": args.barcode_kit,
        "model": args.model,
        "device": args.device,
        "resources": resources,
        "run_as_user": args.run_as_user,
        "run_as_group": args.run_as_group,
        "backoff_limit": args.backoff_limit,
    }
    request_signature = hashlib.sha256(
        json.dumps(
            request_identity,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    labels = {
        "app.kubernetes.io/name": "nanopore-basecall",
        "app.kubernetes.io/managed-by": "nanopore-k8s-client",
    }
    annotations = {
        "nanopore.foodport/request-signature": request_signature,
        "nanopore.foodport/input-fingerprint": input_fingerprint,
        "nanopore.foodport/input-subpath": input_subpath,
        "nanopore.foodport/output-subpath": output_subpath,
        "nanopore.foodport/image": args.image,
    }
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "name": job_name,
            "namespace": args.namespace,
            "labels": labels,
            "annotations": annotations,
        },
        "spec": {
            "backoffLimit": args.backoff_limit,
            "ttlSecondsAfterFinished": args.ttl_seconds_after_finished,
            "template": {
                "metadata": {"labels": labels},
                "spec": {
                    "restartPolicy": "Never",
                    "securityContext": {
                        "runAsNonRoot": True,
                        "runAsUser": args.run_as_user,
                        "runAsGroup": args.run_as_group,
                    },
                    "containers": [
                        {
                            "name": "basecall",
                            "image": args.image,
                            "imagePullPolicy": "IfNotPresent",
                            "args": container_args,
                            "resources": resources,
                            "volumeMounts": [
                                {
                                    "name": "run-data",
                                    "mountPath": "/input",
                                    "subPath": input_subpath,
                                    "readOnly": True,
                                },
                                {
                                    "name": "run-data",
                                    "mountPath": "/output",
                                    "subPath": output_subpath,
                                },
                            ],
                        }
                    ],
                    "volumes": [
                        {
                            "name": "run-data",
                            "persistentVolumeClaim": {
                                "claimName": args.pvc,
                            },
                        }
                    ],
                },
            },
        },
    }


def run_command(
    command: Sequence[str],
    *,
    input_text: str | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    LOGGER.debug("Running command: %s", " ".join(command))
    completed = subprocess.run(
        list(command),
        input=input_text,
        capture_output=True,
        text=True,
        check=False,
    )
    if check and completed.returncode != 0:
        detail = completed.stderr.strip() or completed.stdout.strip()
        raise RuntimeError(
            f"Command failed with exit status {completed.returncode}: "
            f"{' '.join(command)}\n{detail}"
        )
    return completed


def check_permissions(*, namespace: str) -> None:
    checks = (
        ("create", "jobs", None),
        ("get", "jobs", None),
        ("get", "pods", None),
        ("get", "pods", "log"),
    )
    for verb, resource, subresource in checks:
        command = [
            "kubectl",
            "auth",
            "can-i",
            verb,
            resource,
            "--namespace",
            namespace,
        ]
        if subresource:
            command.extend(["--subresource", subresource])
        completed = run_command(command)
        if completed.stdout.strip().lower() != "yes":
            raise PermissionError(
                f"Kubernetes permission denied: {verb} {resource}"
                f"{'/' + subresource if subresource else ''} in {namespace}"
            )


def existing_job(*, namespace: str, job_name: str) -> dict[str, Any] | None:
    command = [
        "kubectl",
        "--namespace",
        namespace,
        "get",
        "job",
        job_name,
        "--output",
        "json",
    ]
    completed = run_command(command, check=False)
    if completed.returncode != 0:
        if "NotFound" in completed.stderr:
            return None
        detail = completed.stderr.strip() or completed.stdout.strip()
        raise RuntimeError(f"Could not inspect existing Job {job_name}: {detail}")
    try:
        result = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(
            f"kubectl returned invalid JSON for Job {job_name}"
        ) from error
    if not isinstance(result, dict):
        raise TypeError(f"Expected Kubernetes Job object for {job_name}")
    return result


def submit_job(
    job: dict[str, Any],
    *,
    output_is_empty: bool,
) -> bool:
    namespace = str(job["metadata"]["namespace"])
    job_name = str(job["metadata"]["name"])
    expected_signature = job["metadata"]["annotations"][
        "nanopore.foodport/request-signature"
    ]
    present = existing_job(namespace=namespace, job_name=job_name)
    if present is not None:
        annotations = present.get("metadata", {}).get("annotations", {})
        if annotations.get("nanopore.foodport/request-signature") != expected_signature:
            raise FileExistsError(
                f"Job {job_name} already exists with a different request. "
                "Choose a new --job-name or inspect/delete the existing Job."
            )
        LOGGER.info("Resuming monitoring of existing matching Job %s", job_name)
        return False

    if not output_is_empty:
        raise FileExistsError(
            f"Output directory is not empty and no matching Kubernetes Job "
            f"exists: {job['metadata']['annotations']['nanopore.foodport/output-subpath']}. "
            "Choose a new output directory or inspect the existing results."
        )

    run_command(
        ["kubectl", "--namespace", namespace, "create", "-f", "-"],
        input_text=json.dumps(job),
    )
    LOGGER.info("Submitted Kubernetes Job %s", job_name)
    return True


def job_status(*, namespace: str, job_name: str) -> dict[str, Any]:
    command = [
        "kubectl",
        "--namespace",
        namespace,
        "get",
        "job",
        job_name,
        "--output",
        "json",
    ]
    completed = run_command(command)
    try:
        result = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(
            f"kubectl returned invalid JSON for Job {job_name}"
        ) from error
    if not isinstance(result, dict):
        raise TypeError(f"Expected Kubernetes Job object for {job_name}")
    return result


def condition_is_true(
    *,
    job: dict[str, Any],
    condition_type: str,
) -> dict[str, Any] | None:
    conditions = job.get("status", {}).get("conditions", [])
    for condition in conditions:
        if (
            condition.get("type") == condition_type
            and str(condition.get("status")).lower() == "true"
        ):
            return condition
    return None


def monitor_job(
    *,
    namespace: str,
    job_name: str,
    poll_seconds: int,
    timeout_hours: int,
) -> None:
    deadline = time.monotonic() + timeout_hours * 3600
    last_summary = ""

    while True:
        job = job_status(namespace=namespace, job_name=job_name)
        complete = condition_is_true(job=job, condition_type="Complete")
        if complete is not None:
            LOGGER.info("Job %s completed successfully", job_name)
            return

        failed = condition_is_true(job=job, condition_type="Failed")
        if failed is not None:
            reason = failed.get("reason", "unspecified failure")
            message = failed.get("message", "")
            raise JobFailedError(f"Job {job_name} failed: {reason} {message}".strip())

        status = job.get("status", {})
        summary = (
            f"active={status.get('active', 0)} "
            f"succeeded={status.get('succeeded', 0)} "
            f"failed={status.get('failed', 0)}"
        )
        if summary != last_summary:
            LOGGER.info("Job %s status: %s", job_name, summary)
            last_summary = summary

        if time.monotonic() >= deadline:
            raise JobTimeoutError(
                f"Stopped waiting after {timeout_hours} hours. Job {job_name} "
                "may still be running; it was not cancelled."
            )
        time.sleep(poll_seconds)


def print_job_logs(*, namespace: str, job_name: str) -> None:
    completed = run_command(
        [
            "kubectl",
            "--namespace",
            namespace,
            "logs",
            f"job/{job_name}",
        ],
        check=False,
    )
    if completed.stdout:
        print(completed.stdout, end="" if completed.stdout.endswith("\n") else "\n")
    if completed.stderr:
        LOGGER.warning("kubectl logs: %s", completed.stderr.strip())
    if completed.returncode != 0:
        LOGGER.warning(
            "Could not retrieve Job logs; inspect with "
            "`kubectl -n %s logs job/%s`",
            namespace,
            job_name,
        )


def is_remote_rsync_destination(value: str) -> bool:
    return ":" in value and not value.startswith("/")


def retrieve_results(
    *,
    output_directory: Path,
    destination: str,
) -> str:
    if is_remote_rsync_destination(destination):
        remote_target = f"{destination.rstrip('/')}/"
        run_command(
            [
                "rsync",
                "--archive",
                "--",
                f"{output_directory}/",
                remote_target,
            ]
        )
        return remote_target

    result_directory = Path(destination).expanduser().resolve()
    if (
        result_directory == output_directory
        or result_directory in output_directory.parents
        or output_directory in result_directory.parents
    ):
        raise ValueError(
            "Retrieval destination must not overlap the persistent output directory"
        )
    result_directory.parent.mkdir(parents=True, exist_ok=True)
    if result_directory.exists() and any(result_directory.iterdir()):
        raise FileExistsError(
            f"Retrieval destination is not empty: {result_directory}"
        )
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
        (
            input_directory,
            output_directory,
            input_subpath,
            output_subpath,
            input_fingerprint,
            output_is_empty,
        ) = inspect_request(args, create_output=not args.dry_run)
        job_name = make_job_name(
            output_directory=output_directory,
            requested_name=args.job_name,
        )
        job = build_job(
            args=args,
            job_name=job_name,
            input_subpath=input_subpath,
            output_subpath=output_subpath,
            input_fingerprint=input_fingerprint,
        )

        if args.dry_run:
            if not output_is_empty:
                LOGGER.warning(
                    "Output directory is non-empty; submission will only be "
                    "allowed if a matching Job already exists"
                )
            print(json.dumps(job, indent=2, sort_keys=True))
            return 0

        if shutil.which("kubectl") is None:
            raise FileNotFoundError("kubectl was not found on PATH")
        check_permissions(namespace=args.namespace)
        submit_job(job, output_is_empty=output_is_empty)

        if args.submit_only:
            print(
                f"Submitted or found matching Job {job_name} in namespace "
                f"{args.namespace}"
            )
            return 0

        try:
            monitor_job(
                namespace=args.namespace,
                job_name=job_name,
                poll_seconds=args.poll_seconds,
                timeout_hours=args.timeout_hours,
            )
        except JobFailedError:
            print_job_logs(namespace=args.namespace, job_name=job_name)
            raise

        print_job_logs(namespace=args.namespace, job_name=job_name)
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
                output_directory=output_directory,
                destination=destination_argument,
            )
            LOGGER.info("Retrieved results to %s", destination)
        else:
            LOGGER.info(
                "Persistent results are available at %s",
                output_directory,
            )
    except KeyboardInterrupt:
        LOGGER.warning(
            "Interrupted locally; the Kubernetes Job was not cancelled. "
            "Use kubectl to inspect or stop it."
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
