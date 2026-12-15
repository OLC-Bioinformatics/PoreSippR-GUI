import argparse
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import submit_basecall


def make_args(*, root, input_directory, output_directory):
    return argparse.Namespace(
        namespace="nanopore",
        pvc="koziollab",
        pvc_root=root,
        input_dir=input_directory,
        local_input_dir=None,
        copy_input=False,
        output_dir=output_directory,
        barcode_kit="TEST-KIT",
        image="registry.example.org/nanopore-basecall:test",
        job_name=None,
        completion_marker=Path(".upload-complete"),
        model="model-v1",
        device="cuda:0",
        gpu_resource="nvidia.com/gpu",
        gpu_count=1,
        cpu_request="4",
        cpu_limit="8",
        memory_request="16Gi",
        memory_limit="32Gi",
        run_as_user=10001,
        run_as_group=10001,
        backoff_limit=0,
        ttl_seconds_after_finished=604800,
        no_retrieve=False,
        local_output_dir=None,
        rsync_output_target=None,
    )


class RequestInspectionTests(unittest.TestCase):
    def test_derives_pvc_relative_subpaths_and_fingerprint(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            input_directory = root / "runs" / "run-1" / "pod5"
            input_directory.mkdir(parents=True)
            (input_directory / "reads.pod5").write_bytes(b"pod5")
            (input_directory / ".upload-complete").touch()
            output_directory = root / "results" / "run-1"
            args = make_args(
                root=root,
                input_directory=input_directory,
                output_directory=output_directory,
            )

            inspected = submit_basecall.inspect_request(args)

            self.assertEqual(inspected[2], "runs/run-1/pod5")
            self.assertEqual(inspected[3], "results/run-1")
            self.assertEqual(len(inspected[4]), 64)
            self.assertTrue(output_directory.is_dir())

    def test_rejects_output_outside_pvc_root(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "share"
            root.mkdir()
            input_directory = root / "run" / "pod5"
            input_directory.mkdir(parents=True)
            (input_directory / "reads.pod5").touch()
            (input_directory / ".upload-complete").touch()
            outside_directory = Path(temporary) / "output"
            args = make_args(
                root=root,
                input_directory=input_directory,
                output_directory=outside_directory,
            )

            with self.assertRaisesRegex(ValueError, "below the PVC root"):
                submit_basecall.inspect_request(args)

    def test_reports_nonempty_output_for_matching_job_resume(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            input_directory = root / "input"
            input_directory.mkdir()
            (input_directory / "reads.pod5").touch()
            (input_directory / ".upload-complete").touch()
            output_directory = root / "output"
            output_directory.mkdir()
            (output_directory / "fastq").mkdir()
            args = make_args(
                root=root,
                input_directory=input_directory,
                output_directory=output_directory,
            )

            inspected = submit_basecall.inspect_request(args)

            self.assertFalse(inspected[5])

    def test_copies_local_pod5_files_and_marks_complete(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source_directory = root / "local-run"
            nested = source_directory / "nested"
            nested.mkdir(parents=True)
            (nested / "reads.pod5").write_bytes(b"pod5-data")
            (nested / "notes.txt").write_text("not copied", encoding="utf-8")
            input_directory = root / "share" / "runs" / "run-1" / "pod5"
            pvc_root = root / "share"
            pvc_root.mkdir()
            args = make_args(
                root=pvc_root,
                input_directory=input_directory,
                output_directory=pvc_root / "results" / "run-1",
            )
            args.copy_input = True
            args.local_input_dir = source_directory

            inspected = submit_basecall.inspect_request(args)

            self.assertEqual(inspected[2], "runs/run-1/pod5")
            self.assertEqual(
                (input_directory / "nested" / "reads.pod5").read_bytes(),
                b"pod5-data",
            )
            self.assertFalse((input_directory / "nested" / "notes.txt").exists())
            marker = input_directory / ".upload-complete"
            self.assertTrue(marker.is_file())
            self.assertIn("pod5_file_count=1", marker.read_text(encoding="utf-8"))

    def test_dry_run_does_not_stage_local_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source_directory = root / "local-run"
            source_directory.mkdir()
            (source_directory / "reads.pod5").write_bytes(b"pod5-data")
            pvc_root = root / "share"
            pvc_root.mkdir()
            input_directory = pvc_root / "runs" / "run-1" / "pod5"
            args = make_args(
                root=pvc_root,
                input_directory=input_directory,
                output_directory=pvc_root / "results" / "run-1",
            )
            args.copy_input = True
            args.local_input_dir = source_directory

            inspected = submit_basecall.inspect_request(args, create_output=False)

            self.assertEqual(inspected[2], "runs/run-1/pod5")
            self.assertFalse(input_directory.exists())
            self.assertFalse((pvc_root / "results").exists())

    def test_rejects_stale_pod5_files_in_staging_destination(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source_directory = root / "local-run"
            source_directory.mkdir()
            (source_directory / "reads.pod5").write_bytes(b"current")
            pvc_root = root / "share"
            input_directory = pvc_root / "runs" / "run-1" / "pod5"
            input_directory.mkdir(parents=True)
            (input_directory / "stale.pod5").write_bytes(b"stale")
            args = make_args(
                root=pvc_root,
                input_directory=input_directory,
                output_directory=pvc_root / "results" / "run-1",
            )
            args.copy_input = True
            args.local_input_dir = source_directory

            with self.assertRaisesRegex(FileExistsError, "not present"):
                submit_basecall.inspect_request(args)

    def test_no_copy_requires_completion_marker(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            input_directory = root / "input"
            input_directory.mkdir()
            (input_directory / "reads.pod5").touch()
            args = make_args(
                root=root,
                input_directory=input_directory,
                output_directory=root / "output",
            )

            with self.assertRaisesRegex(FileNotFoundError, "completion marker"):
                submit_basecall.inspect_request(args)


class JobManifestTests(unittest.TestCase):
    def test_builds_pvc_mounts_and_gpu_request(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            input_directory = root / "input"
            output_directory = root / "output"
            input_directory.mkdir()
            output_directory.mkdir()
            args = make_args(
                root=root,
                input_directory=input_directory,
                output_directory=output_directory,
            )

            manifest = submit_basecall.build_job(
                args=args,
                job_name="np-bc-run-123",
                input_subpath="input",
                output_subpath="output",
                input_fingerprint="a" * 64,
            )
            container = manifest["spec"]["template"]["spec"]["containers"][0]

            self.assertEqual(manifest["kind"], "Job")
            self.assertEqual(
                container["resources"]["limits"]["nvidia.com/gpu"],
                1,
            )
            self.assertTrue(container["volumeMounts"][0]["readOnly"])
            self.assertEqual(container["args"][1], "/input")
            self.assertEqual(container["args"][3], "/output")
            self.assertEqual(
                manifest["metadata"]["annotations"][
                    "nanopore.foodport/input-fingerprint"
                ],
                "a" * 64,
            )

    def test_default_job_name_is_dns_compatible_and_stable(self):
        output = Path("/mnt/koziollab/results/run 1")
        first = submit_basecall.make_job_name(
            output_directory=output,
            requested_name=None,
        )
        second = submit_basecall.make_job_name(
            output_directory=output,
            requested_name=None,
        )

        self.assertEqual(first, second)
        self.assertLessEqual(len(first), 63)
        self.assertRegex(first, r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$")

    def test_request_signature_changes_with_model(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            input_directory = root / "input"
            output_directory = root / "output"
            input_directory.mkdir()
            output_directory.mkdir()
            args = make_args(
                root=root,
                input_directory=input_directory,
                output_directory=output_directory,
            )
            first = submit_basecall.build_job(
                args=args,
                job_name="np-bc-run-123",
                input_subpath="input",
                output_subpath="output",
                input_fingerprint="a" * 64,
            )
            args.model = "different-model"
            second = submit_basecall.build_job(
                args=args,
                job_name="np-bc-run-123",
                input_subpath="input",
                output_subpath="output",
                input_fingerprint="a" * 64,
            )

            first_signature = first["metadata"]["annotations"][
                "nanopore.foodport/request-signature"
            ]
            second_signature = second["metadata"]["annotations"][
                "nanopore.foodport/request-signature"
            ]
            self.assertNotEqual(first_signature, second_signature)


class ExistingJobTests(unittest.TestCase):
    def test_resumes_same_job_with_nonempty_output(self):
        job = {
            "metadata": {
                "name": "np-bc-run-123",
                "namespace": "nanopore",
                "annotations": {
                    "nanopore.foodport/request-signature": "a" * 64,
                },
            },
        }
        existing = {
            "metadata": {
                "annotations": {
                    "nanopore.foodport/request-signature": "a" * 64,
                },
            },
        }

        with patch.object(
            submit_basecall,
            "existing_job",
            return_value=existing,
        ):
            submitted = submit_basecall.submit_job(job, output_is_empty=False)

        self.assertFalse(submitted)

    def test_rejects_nonempty_output_without_job(self):
        job = {
            "metadata": {
                "name": "np-bc-run-123",
                "namespace": "nanopore",
                "annotations": {
                    "nanopore.foodport/request-signature": "a" * 64,
                    "nanopore.foodport/output-subpath": "results/run-1",
                },
            },
        }

        with patch.object(
            submit_basecall,
            "existing_job",
            return_value=None,
        ), self.assertRaisesRegex(FileExistsError, "not empty"):
            submit_basecall.submit_job(job, output_is_empty=False)


class RetrieveResultsTests(unittest.TestCase):
    def test_copies_results_to_local_destination(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "shared" / "output"
            fastq = source / "fastq" / "barcode01" / "reads.fastq"
            fastq.parent.mkdir(parents=True)
            fastq.write_text("@read\nACGT\n+\n!!!!\n", encoding="ascii")
            (source / "run-metadata.json").write_text(
                json.dumps({"dorado_version": "2.1.2"}),
                encoding="utf-8",
            )
            destination = root / "local-results"

            result = submit_basecall.retrieve_results(
                output_directory=source,
                destination=str(destination),
            )

            copied_fastq = (
                destination / "fastq" / "barcode01" / "reads.fastq"
            )
            self.assertEqual(result, str(destination.resolve()))
            self.assertEqual(copied_fastq.read_text(encoding="ascii"), fastq.read_text(encoding="ascii"))
            self.assertTrue(
                (destination / "run-metadata.json").is_file()
            )

    def test_rejects_local_retrieval_overlapping_shared_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "shared" / "results" / "run-1"
            source.mkdir(parents=True)

            with self.assertRaisesRegex(ValueError, "must not overlap"):
                submit_basecall.retrieve_results(
                    output_directory=source,
                    destination=str(root / "shared" / "results"),
                )

    def test_uses_rsync_for_remote_retrieval(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "output"
            source.mkdir()

            with patch.object(submit_basecall, "run_command") as run:
                target = submit_basecall.retrieve_results(
                    output_directory=source,
                    destination="user@workstation:/data/fastq",
                )

            self.assertEqual(target, "user@workstation:/data/fastq/")
            run.assert_called_once_with(
                [
                    "rsync",
                    "--archive",
                    "--",
                    f"{source}/",
                    target,
                ]
            )


if __name__ == "__main__":
    unittest.main()
