# Remote Kubernetes submitter

`submit_basecall.py` runs on a system with:

- access to the supplied local POD5 directory;
- access to the file server at the path passed as `--pvc-root`;
- `kubectl` configured for the target cluster and permission to create/read
  Jobs, inspect Pods, and read Pod logs; and
- the PVC name and an image reference the cluster can pull.

The wrapper copies POD5 files from `--local-input-dir` to the PVC-backed
`--input-dir` by default, preserving their directory layout. It copies only
`.pod5` files (case-insensitive), checks for source changes and verifies the
destination inventory, then atomically writes `.upload-complete`. Existing
POD5 files in the destination that do not match the source inventory cause an
error. The source directory must be visible to the host running the wrapper.
If the files are on a separate workstation, transfer them to that host first
using the existing transfer route.

The wrapper assumes `--pvc-root` on the host corresponds exactly to the PVC
root. It converts paths below that root into Kubernetes `subPath`s, mounts
input read-only at `/input`, mounts output at `/output`, creates the Job,
monitors it, prints final logs, and retrieves results by default. The
user account running this script must be able to write to the PVC-backed
directories. The Job defaults to that account's numeric UID/GID; override
`--run-as-user` and `--run-as-group` if cluster policy or the NFS export
requires another approved, non-root identity. The image defaults to UID/GID
`10001:10001` when run outside this Kubernetes submitter.

## Dry run

No cluster connection is needed to validate local paths or print the Job
manifest. For example:

```sh
python3 submit_basecall.py \
  --namespace nanopore \
  --pvc koziollab \
  --pvc-root /mnt/koziollab \
  --local-input-dir /path/to/local/run \
  --input-dir /mnt/koziollab/runs/run-001/pod5 \
  --output-dir /mnt/koziollab/results/run-001 \
  --barcode-kit SQK-RBK114-24 \
  --image registry.example.org/project/nanopore-basecall:dorado-2.1.2-v5.2.0 \
  --dry-run
```

Replace the example namespace, PVC, image, input/output paths, and barcode
kit. `--dry-run` does not copy files or create the PVC input/output
directories. The local input directory must already exist and contain POD5
files.

## Submit, monitor, and retrieve

Run the same command without `--dry-run`. On successful completion the
wrapper copies the results to the exact directory passed to
`--local-output-dir`. If omitted, the destination defaults to
`./nanopore-results/<job-name>` on the system running the wrapper:

```sh
python3 submit_basecall.py \
  --namespace nanopore \
  --pvc koziollab \
  --pvc-root /mnt/koziollab \
  --local-input-dir /path/to/local/run \
  --input-dir /mnt/koziollab/runs/run-001/pod5 \
  --output-dir /mnt/koziollab/results/run-001 \
  --barcode-kit SQK-RBK114-24 \
  --image registry.example.org/project/nanopore-basecall:dorado-2.1.2-v5.2.0 \
  --local-output-dir "$HOME/fastq/run-001"
```

The selected local output directory may already exist only if it is empty;
nonempty destinations are not overwritten. Use `--rsync-output-target
user@host:/path/to/results/run-001` to send results over SSH/rsync instead.
This requires SSH connectivity and `rsync` on the submitting system and
destination. Use `--no-retrieve` to leave results only on the shared file
server. `--submit-only` submits or resumes the Job and exits without
monitoring or retrieval.

To use POD5 files already present on the PVC, omit `--local-input-dir` and
pass `--no-copy-input`. The input directory must contain `.upload-complete`;
create it only after confirming the existing transfer is complete. A
different relative marker name can be selected with `--completion-marker`.

The `--pvc-root` mapping is a critical assumption: the portion of a host path
below this root must correspond to the same relative path inside the PVC.
For example, `/mnt/koziollab/runs/run-001/pod5` becomes PVC subPath
`runs/run-001/pod5`. Confirm the PVC root and subPath behavior with the
administrator before processing valuable data.

## Defaults and behavior

- One GPU, resource name `nvidia.com/gpu`, CPU request/limit `4`/`8`, and
  memory request/limit `16Gi`/`32Gi`. These are initial estimates, not
  benchmarks; all can be overridden on the command line.
- The default model is
  `dna_r10.4.1_e8.2_400bps_fast@v5.2.0`; default device is `cuda:all`.
- The default retry limit is zero to avoid duplicate basecalling and output
  collisions. A completed Job object is retained for seven days.
- A timeout stops this client from waiting but does not cancel the Kubernetes
  Job. Ctrl-C likewise leaves the Job running.
- The deterministic Job name and request signature allow an identical
  invocation to resume monitoring. A conflicting request with the same Job
  name is rejected.
- `--no-copy-input` and `--no-retrieve` can be used when staging or collecting
  files separately.

The wrapper does not implement Redmine automation, mapping, streaming, or
file upload from a separate workstation. Those remain later workflow phases.
