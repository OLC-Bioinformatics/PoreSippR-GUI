import argparse
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import submit_basecall


class InputStagingTests(unittest.TestCase):
    def test_stages_pod5_recursively_and_writes_marker(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            (source / "nested").mkdir(parents=True)
            (source / "nested" / "reads.pod5").write_bytes(b"pod5-data")
            (source / "notes.txt").write_text("skip", encoding="utf-8")
            destination = root / "shared" / "run" / "pod5"

            submit_basecall.stage_pod5_files(
                source_directory=source,
                destination_directory=destination,
                marker_relative=Path(".upload-complete"),
                source_files=submit_basecall.pod5_files_in(source),
            )

            self.assertEqual(
                (destination / "nested" / "reads.pod5").read_bytes(),
                b"pod5-data",
            )
            self.assertFalse((destination / "notes.txt").exists())
            marker = (destination / ".upload-complete").read_text(encoding="utf-8")
            self.assertIn("pod5_file_count=1", marker)

    def test_rejects_stale_pod5_at_destination(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            source.mkdir()
            (source / "current.pod5").write_bytes(b"current")
            destination = root / "shared"
            destination.mkdir()
            (destination / "stale.pod5").write_bytes(b"stale")

            with self.assertRaisesRegex(FileExistsError, "not present"):
                submit_basecall.stage_pod5_files(
                    source_directory=source,
                    destination_directory=destination,
                    marker_relative=Path(".upload-complete"),
                    source_files=submit_basecall.pod5_files_in(source),
                )


class SlurmScriptTests(unittest.TestCase):
    def test_builds_sid_gpu_script_with_conda_and_basecall(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            args = argparse.Namespace(
                partition="gpu",
                gpu_count=1,
                cpus_per_task=8,
                memory="64G",
                time_limit="04:00:00",
                account=None,
                qos=None,
                module_init=Path("/usr/share/lmod/lmod/init/bash"),
                miniforge_module="miniforge/1.0",
                barcode_kit="SQK-RBK114-24",
                model="model-v1",
                device="cuda:all",
            )
            content = submit_basecall.build_sbatch_script(
                args=args,
                job_name="np-bc-test-123",
                input_directory=root / "input",
                output_directory=root / "output",
                conda_prefix=root / "env",
                basecall_script=root / "job" / "basecall.py",
                support_directory=root / "job",
            )

            self.assertIn("#SBATCH --partition=gpu", content)
            self.assertIn("#SBATCH --gres=gpu:1", content)
            self.assertIn("#SBATCH --cpus-per-task=8", content)
            self.assertIn("#SBATCH --mem=64G", content)
            self.assertIn("#SBATCH --error=", content)
            self.assertIn("module load miniforge/1.0", content)
            self.assertIn("conda activate", content)
            self.assertIn("--barcode-kit SQK-RBK114-24", content)
            self.assertIn("--device cuda:all", content)

    def test_rejects_time_limit_with_non_time_format(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            args = argparse.Namespace(
                time_limit="four-hours",
                no_retrieve=False,
                local_output_dir=None,
                rsync_output_target=None,
                shared_root=root,
            )
            with self.assertRaisesRegex(ValueError, "Time limit"):
                submit_basecall.validate_request(args)

    def test_request_signature_changes_when_basecall_script_changes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            script = root / "basecall.py"
            script.write_text("first version", encoding="utf-8")
            args = submit_basecall.parse_arguments(
                [
                    "--input-dir",
                    str(root / "input"),
                    "--output-dir",
                    str(root / "output"),
                    "--barcode-kit",
                    "SQK-RBK114-24",
                    "--conda-prefix",
                    str(root / "conda-env"),
                ]
            )
            signature = submit_basecall.make_request_signature(
                args=args,
                job_name="np-bc-test",
                input_fingerprint="input",
                input_subpath="run/pod5",
                output_subpath="run/basecalling",
                basecall_script=script,
            )
            script.write_text("second version", encoding="utf-8")

            changed_signature = submit_basecall.make_request_signature(
                args=args,
                job_name="np-bc-test",
                input_fingerprint="input",
                input_subpath="run/pod5",
                output_subpath="run/basecalling",
                basecall_script=script,
            )

            self.assertNotEqual(signature, changed_signature)


class CommandTests(unittest.TestCase):
    def test_dry_run_does_not_stage_or_create_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            shared = root / "shared"
            shared.mkdir()
            source = root / "source"
            source.mkdir()
            (source / "reads.pod5").write_bytes(b"pod5-data")
            conda_prefix = root / "conda-env"
            conda_prefix.mkdir()
            input_directory = shared / "run-1" / "pod5"
            output_directory = shared / "run-1" / "basecalling"
            stdout = io.StringIO()

            with contextlib.redirect_stdout(stdout):
                result = submit_basecall.main(
                    [
                        "--shared-root",
                        str(shared),
                        "--local-input-dir",
                        str(source),
                        "--input-dir",
                        str(input_directory),
                        "--output-dir",
                        str(output_directory),
                        "--barcode-kit",
                        "SQK-RBK114-24",
                        "--conda-prefix",
                        str(conda_prefix),
                        "--dry-run",
                    ]
                )

            self.assertEqual(result, 0)
            self.assertIn("#SBATCH --gres=gpu:1", stdout.getvalue())
            self.assertFalse(input_directory.exists())
            self.assertFalse(output_directory.exists())

    def test_sbatch_failure_reports_stderr(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.object(
                submit_basecall.subprocess,
                "run",
                return_value=argparse.Namespace(
                    returncode=1,
                    stdout="",
                    stderr="invalid account",
                ),
            ):
                with self.assertRaisesRegex(RuntimeError, "invalid account"):
                    submit_basecall.submit_or_resume(
                        script_path=root / "job.sbatch",
                        state_path=root / "submission.json",
                        signature="a" * 64,
                        job_name="np-bc-test",
                        output_is_empty=True,
                    )


class JobStateTests(unittest.TestCase):
    def test_resumes_matching_slurm_submission(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state_path = root / "submission.json"
            state_path.write_text(
                json.dumps(
                    {
                        "job_id": "12345",
                        "job_name": "np-bc-test",
                        "signature": "a" * 64,
                    }
                ),
                encoding="utf-8",
            )

            job_id, submitted = submit_basecall.submit_or_resume(
                script_path=root / "job.sbatch",
                state_path=state_path,
                signature="a" * 64,
                job_name="np-bc-test",
                output_is_empty=False,
            )

            self.assertEqual(job_id, "12345")
            self.assertFalse(submitted)

    def test_reads_completed_state_from_sacct(self):
        responses = [
            argparse.Namespace(returncode=0, stdout="", stderr=""),
            argparse.Namespace(
                returncode=0,
                stdout="12345|COMPLETED|0:0\n12345.batch|COMPLETED|0:0\n",
                stderr="",
            ),
        ]
        with patch.object(
            submit_basecall.subprocess,
            "run",
            side_effect=responses,
        ):
            self.assertEqual(
                submit_basecall.query_job_status("12345"),
                ("COMPLETED", "0:0"),
            )

    def test_reads_active_state_from_squeue(self):
        with patch.object(
            submit_basecall.subprocess,
            "run",
            return_value=argparse.Namespace(
                returncode=0,
                stdout="RUNNING\n",
                stderr="",
            ),
        ):
            self.assertEqual(
                submit_basecall.query_job_status("12345"),
                ("RUNNING", ""),
            )


class RetrievalTests(unittest.TestCase):
    def test_copies_results_into_exact_empty_destination(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "shared" / "output"
            fastq = source / "fastq" / "barcode01" / "reads.fastq"
            fastq.parent.mkdir(parents=True)
            fastq.write_text("@read\nACGT\n+\n!!!!\n", encoding="ascii")
            destination = root / "retrieved" / "run-1"

            result = submit_basecall.retrieve_results(
                output_directory=source,
                destination=str(destination),
            )

            self.assertEqual(result, str(destination.resolve()))
            self.assertTrue((destination / "fastq" / "barcode01" / "reads.fastq").is_file())


if __name__ == "__main__":
    unittest.main()
