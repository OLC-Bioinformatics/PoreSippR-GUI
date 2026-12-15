import argparse
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import basecall


class ValidatePathsTests(unittest.TestCase):
    def test_requires_pod5_input(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            input_directory = root / "input"
            input_directory.mkdir()
            output_directory = root / "output"

            with self.assertRaises(FileNotFoundError):
                basecall.validate_paths(
                    input_directory=input_directory,
                    output_directory=output_directory,
                )

    def test_rejects_output_inside_input(self):
        with tempfile.TemporaryDirectory() as temporary:
            input_directory = Path(temporary) / "input"
            input_directory.mkdir()
            (input_directory / "reads.pod5").touch()
            output_directory = input_directory / "output"

            with self.assertRaisesRegex(ValueError, "inside it"):
                basecall.validate_paths(
                    input_directory=input_directory,
                    output_directory=output_directory,
                )


class RunBasecallingTests(unittest.TestCase):
    def test_runs_basecaller_then_demux_and_writes_metadata(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            input_directory = root / "input"
            input_directory.mkdir()
            (input_directory / "reads.pod5").touch()
            output_directory = root / "output"
            models_directory = root / "models"
            model_directory = models_directory / "model-v1"
            model_directory.mkdir(parents=True)
            args = argparse.Namespace(
                input_dir=input_directory,
                output_dir=output_directory,
                barcode_kit="TEST-KIT",
                model="model-v1",
                device="cuda:0",
                dorado="/usr/bin/true",
            )
            commands = []

            def fake_run(command, **kwargs):
                commands.append(command)
                if command[1] == "--version":
                    return SimpleNamespace(stdout="Dorado 2.1.2")
                if command[1] == "basecaller":
                    kwargs["stdout"].write(b"bam-data")
                elif command[1] == "demux":
                    demux_directory = Path(command[command.index("--output-dir") + 1])
                    fastq = demux_directory / "barcode01" / "reads.fastq"
                    fastq.parent.mkdir(parents=True)
                    fastq.write_text("@read\nACGT\n+\n!!!!\n", encoding="ascii")
                return SimpleNamespace(stdout="")

            with patch.dict(
                "os.environ",
                {"DORADO_MODELS_DIRECTORY": str(models_directory)},
            ), patch.object(
                basecall.subprocess,
                "run",
                side_effect=fake_run,
            ):
                fastq_output = basecall.run_basecalling(args)

            self.assertEqual(fastq_output, output_directory / "fastq")
            self.assertTrue((fastq_output / "barcode01" / "reads.fastq").is_file())
            self.assertTrue((output_directory / "run-metadata.json").is_file())
            self.assertEqual(commands[1][1], "basecaller")
            self.assertEqual(commands[1][-4:], ["--device", "cuda:0", "--kit-name", "TEST-KIT"])
            self.assertEqual(commands[2][1], "demux")
            self.assertIn("--emit-fastq", commands[2])
            self.assertIn("--no-classify", commands[2])

    def test_propagates_dorado_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            input_directory = root / "input"
            input_directory.mkdir()
            (input_directory / "reads.pod5").touch()
            output_directory = root / "output"
            models_directory = root / "models"
            (models_directory / "model-v1").mkdir(parents=True)
            args = argparse.Namespace(
                input_dir=input_directory,
                output_dir=output_directory,
                barcode_kit="TEST-KIT",
                model="model-v1",
                device="cuda:0",
                dorado="/usr/bin/true",
            )

            with patch.dict(
                "os.environ",
                {"DORADO_MODELS_DIRECTORY": str(models_directory)},
            ), patch.object(
                basecall.subprocess,
                "run",
                side_effect=subprocess.CalledProcessError(1, ["dorado"]),
            ):
                with self.assertRaises(subprocess.CalledProcessError):
                    basecall.run_basecalling(args)


if __name__ == "__main__":
    unittest.main()
