# SID Slurm basecalling (Phase 0.5)

This standalone workflow runs a completed POD5 run on SID's Slurm GPU
partition. It uses a Conda environment for Python and nanopore/mapping tools,
and installs Dorado 2.1.2 plus its model into that environment. It reuses the
SID-specific finite-run entrypoint in [`basecall.py`](basecall.py). The SID
files are independent of the Kubernetes and cloud Batch workflows; they do not
require Kubernetes, a container runtime, Redmine, mapping, or streaming.

Run the submitter on a SID login/submit host, not on a compute node. The
submitter needs `sbatch`, `squeue`, and `sacct`, and must be able to access
the local POD5 source and the shared filesystem. The shared input/output
paths must also be visible to compute nodes. The current known shared mount
is `/mnt/koziollab`; confirm the Conda prefix is also readable from compute
nodes (a shared home directory is a common option).

## Conda environment setup

The SID quickstart documents `module load miniforge/1.0` and user-managed
Conda environments. Create the environment once, in a location visible from
compute nodes:

```sh
cd PoreSippR-GUI/slurm
bash setup_environment.sh "$HOME/conda-envs/nanopore"
```

The environment specification includes Python 3.12 and the listed
PoreSippR/Nanopore tools for later mapping work: minimap2, samtools, POD5,
pysam, pandas, and PyYAML. Azure Blob libraries and test-only pytest are
omitted because this phase runs directly against shared storage and performs
basecalling only.

Dorado is installed from ONT's official `linux-x64` archive rather than
assumed to be available as a Conda package. The setup script verifies the
archive SHA-256 from the existing Dorado installation notes, installs Dorado
2.1.2 under the Conda prefix, then downloads
`dna_r10.4.1_e8.2_400bps_fast@v5.2.0` once. Setup therefore needs access to
the ONT download endpoints. It uses normal TLS verification; do not disable
certificate checks. If outbound downloads are unavailable, stage the
verified archive/model through an approved path before installation.

After setup, verify the environment on a login node:

```sh
source /usr/share/lmod/lmod/init/bash
module load miniforge/1.0
source "$(conda info --base)/etc/profile.d/conda.sh"
conda activate "$HOME/conda-envs/nanopore"
dorado --version
python --version
```

## Submit, monitor, and retrieve

The wrapper copies POD5 files recursively from the host-visible source folder
to the shared `--input-dir` by default, preserves relative paths, verifies
that the source did not change during copying, and writes `.upload-complete`
only after successful staging. The output and Slurm job support/log
directories must be below `--shared-root`.

```sh
python3 submit_basecall.py \
  --shared-root /mnt/koziollab \
  --local-input-dir /path/to/local/completed-run \
  --input-dir /mnt/koziollab/nanopore/run-001/pod5 \
  --output-dir /mnt/koziollab/nanopore/run-001/basecalling \
  --barcode-kit SQK-RBK114-24 \
  --conda-prefix "$HOME/conda-envs/nanopore" \
  --local-output-dir "$HOME/nanopore-results/run-001"
```

The SID quickstart documents partition `gpu`, `--gres=gpu:1`, and one A100.
The wrapper defaults to those GPU settings and uses the guide's example
values of 8 CPUs, 64 GB memory, and four hours as initial, configurable
requests. These are not measured production requirements. Adjust with
`--partition`, `--gpu-count`, `--cpus-per-task`, `--memory`, and
`--time-limit`; add `--account` or `--qos` if SID requires them.

`--dry-run` prints the generated Slurm script but does not stage input or
submit work. `--submit-only` submits and prints the Slurm job ID without
waiting. An identical later invocation resumes monitoring the recorded job;
a conflicting request that reuses the same output/job name is rejected.
Polling uses `squeue` while the job is active and `sacct` to identify its
final state. A timeout or Ctrl-C does not cancel the job; use `scancel
<job-id>` explicitly if cancellation is intended.

On success, results are copied to the exact `--local-output-dir`, which must
be empty if it already exists. If omitted, the default is
`./nanopore-results/<job-name>` on the submitter host. Use
`--rsync-output-target user@host:/path/to/run` to transfer over SSH/rsync, or
`--no-retrieve` to leave results on the shared filesystem. The original POD5
files are retained.

To use POD5 files that are already staged, omit `--local-input-dir` and use
`--no-copy-input`; `.upload-complete` must already exist in `--input-dir`.

## Generated files and logs

The wrapper places a copy of `basecall.py`, the generated `job.sbatch`,
submission state, and Slurm stdout/stderr log under a hidden job directory
next to the output directory. Keep these records for troubleshooting. The
basecaller writes the intermediate basecalls BAM under the output directory
before demultiplexing, so confirm shared-storage capacity and I/O performance
with a small representative run.

## First-run checks

1. Verify the Conda prefix and model are visible from compute nodes.
2. Submit a small POD5 run and confirm the scheduled node is the GPU node.
3. Confirm Dorado detects the allocated A100 and completes basecalling and
   demultiplexing; it does not silently fall back to CPU.
4. Check Slurm state/exit code, logs, FASTQ files, `run-metadata.json`, and
   retrieval.
5. Record elapsed time, memory use, GPU use, shared storage throughput, and
   output size before tuning resource requests.

The quickstart does not establish that the account may use every option in
the examples, that compute nodes can access every filesystem path, or that
the GPU node has outbound network access. Confirm those operational details
with SID as needed. Mapping metadata is intentionally not required for this
basecalling-only phase; mapping can be added later using the included
minimap2/samtools environment.
