#!/usr/bin/env python3
"""Dorado basecalling and demultiplexing entrypoint for a Kubernetes Job."""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence


LOGGER = logging.getLogger("nanopore.basecall")
FASTQ_SUFFIXES = (".fastq", ".fastq.gz")


def parse_arguments(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--input-dir",
        required=True,
        type=Path,
        help="Directory containing the completed POD5 input set",
    )
    parser.add_argument(
        "--output-dir",
        required=True,
        type=Path,
        help="New or empty persistent directory for FASTQ and run metadata",
    )
    parser.add_argument(
        "--barcode-kit",
        required=True,
        help="ONT barcode kit name passed to Dorado",
    )
    parser.add_argument(
        "--model",
        default=os.environ.get("DORADO_MODEL", ""),
        help="Installed Dorado model name or model directory",
    )
    parser.add_argument(
        "--device",
        default=os.environ.get("DORADO_DEVICE", "cuda:all"),
        help="Dorado device selector; no automatic CPU fallback is attempted",
    )
    parser.add_argument(
        "--dorado",
        default=os.environ.get("DORADO_PATH", "dorado"),
        help="Dorado executable name or path",
    )
    return parser.parse_args(argv)


def resolve_model(*, value: str, models_directory: Path) -> Path:
    model_path = Path(value).expanduser()
    if model_path.is_dir():
        return model_path.resolve()

    installed_model = models_directory / value
    if installed_model.is_dir():
        return installed_model.resolve()

    raise FileNotFoundError(
        f"Dorado model is not installed: {value} "
        f"(checked {installed_model})"
    )


def validate_paths(
    *,
    input_directory: Path,
    output_directory: Path,
) -> tuple[Path, Path]:
    input_path = input_directory.expanduser().resolve()
    output_path = output_directory.expanduser().resolve()

    if not input_path.is_dir():
        raise NotADirectoryError(f"POD5 input directory does not exist: {input_path}")

    if output_path == input_path or input_path in output_path.parents:
        raise ValueError(
            "Output directory must not be the POD5 input directory "
            "or a directory inside it"
        )

    pod5_found = any(
        path.is_file() and path.suffix.lower() == ".pod5"
        for path in input_path.rglob("*")
    )
    if not pod5_found:
        raise FileNotFoundError(f"No POD5 files found under {input_path}")

    if output_path.exists():
        if not output_path.is_dir():
            raise NotADirectoryError(
                f"Output path exists but is not a directory: {output_path}"
            )
        if any(output_path.iterdir()):
            raise FileExistsError(
                f"Output directory is not empty: {output_path}"
            )
    else:
        output_path.mkdir(parents=True)

    return input_path, output_path


def run_basecalling(args: argparse.Namespace) -> Path:
    dorado = shutil.which(args.dorado)
    if dorado is None:
        raise FileNotFoundError(f"Dorado executable not found: {args.dorado}")

    input_directory, output_directory = validate_paths(
        input_directory=args.input_dir,
        output_directory=args.output_dir,
    )
    model_path = resolve_model(
        value=args.model,
        models_directory=Path(
            os.environ.get("DORADO_MODELS_DIRECTORY", "/opt/ont/models")
        ),
    )

    version_result = subprocess.run(
        [dorado, "--version"],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    dorado_version = version_result.stdout.strip()
    LOGGER.info("Using %s", dorado_version)
    LOGGER.info("Using model %s", model_path)
    LOGGER.info("Reading POD5 files from %s", input_directory)
    LOGGER.info("Writing FASTQ output to %s", output_directory)

    with tempfile.TemporaryDirectory(
        prefix=".dorado-basecall-",
        dir=output_directory,
    ) as temporary_name:
        working_directory = Path(temporary_name)
        basecalls_bam = working_directory / "basecalls.bam"
        demux_directory = working_directory / "demux"
        demux_directory.mkdir()

        basecaller_command = [
            dorado,
            "basecaller",
            str(model_path),
            str(input_directory),
            "--recursive",
            "--device",
            args.device,
            "--kit-name",
            args.barcode_kit,
        ]
        LOGGER.info("Running Dorado basecaller")
        with basecalls_bam.open("wb") as bam_handle:
            subprocess.run(
                basecaller_command,
                check=True,
                stdout=bam_handle,
            )

        if not basecalls_bam.is_file() or basecalls_bam.stat().st_size == 0:
            raise RuntimeError("Dorado basecaller produced an empty BAM")

        demux_command = [
            dorado,
            "demux",
            "--emit-fastq",
            "--no-classify",
            "--output-dir",
            str(demux_directory),
            str(basecalls_bam),
        ]
        LOGGER.info("Demultiplexing basecalls to FASTQ")
        subprocess.run(demux_command, check=True)

        fastq_files = sorted(
            path
            for path in demux_directory.rglob("*")
            if path.is_file() and path.name.endswith(FASTQ_SUFFIXES)
        )
        if not fastq_files:
            raise RuntimeError("Dorado demultiplexing produced no FASTQ files")

        fastq_output = output_directory / "fastq"
        if fastq_output.exists():
            raise FileExistsError(f"FASTQ output already exists: {fastq_output}")
        os.replace(demux_directory, fastq_output)

    output_files = sorted(
        path
        for path in fastq_output.rglob("*")
        if path.is_file() and path.name.endswith(FASTQ_SUFFIXES)
    )
    metadata = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "dorado_version": dorado_version,
        "model": str(model_path),
        "barcode_kit": args.barcode_kit,
        "device": args.device,
        "input_directory": str(input_directory),
        "fastq_files": [
            {
                "path": str(path.relative_to(output_directory)),
                "size_bytes": path.stat().st_size,
            }
            for path in output_files
        ],
    }

    metadata_path = output_directory / "run-metadata.json"
    temporary_metadata_path = output_directory / ".run-metadata.json.tmp"
    with temporary_metadata_path.open("w", encoding="utf-8") as handle:
        json.dump(metadata, handle, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary_metadata_path, metadata_path)

    LOGGER.info("Created %d FASTQ file(s)", len(output_files))
    LOGGER.info("Run metadata: %s", metadata_path)
    return fastq_output


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(message)s",
    )
    args = parse_arguments(argv)

    try:
        run_basecalling(args)
    except (
        OSError,
        RuntimeError,
        subprocess.SubprocessError,
        ValueError,
    ):
        LOGGER.exception("Basecalling job failed")
        return 1

    LOGGER.info("Basecalling job completed successfully")
    return 0


if __name__ == "__main__":
    sys.exit(main())
