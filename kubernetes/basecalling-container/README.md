# Dorado basecalling container

This image is the finite-run, basecalling-only starting point for the
Kubernetes workflow. It runs Dorado basecalling and demultiplexing, writes
FASTQ plus `run-metadata.json` to a mounted output directory, and exits. It
does not run mapping, read Redmine, transfer files, or watch for streaming
POD5 uploads.

The image uses Dorado 2.1.2 and the model
`dna_r10.4.1_e8.2_400bps_fast@v5.2.0`, matching the supplied installer and
the current FoodPort/PoreSippR scheduler default. The image is built for
`linux/amd64`. Confirm that this model, Dorado release, device, and ONT barcode
kit are appropriate for the run and available cluster GPUs before production
use.

## What is included

- `Dockerfile`: installs the pinned Dorado archive, verifies its supplied
  SHA-256, downloads the model over verified TLS, and installs the CLI.
- `basecall.py`: validates mounted input/output paths and runs the same
  basecaller-then-demultiplex pattern used by the PoreSippR scheduler.

The Python entrypoint uses only the standard library. The PoreSippR Conda
environment is intentionally not installed yet: its mapping and cloud
dependencies are not required for this first-stage container. Add the
necessary mapping environment and tools in the mapping phase.

The model is downloaded during image build so a Job does not need external
network access or a model download at runtime. This makes the initial image
large. If that is impractical for the cluster registry, move the model to an
administrator-managed read-only PVC or a separately versioned model image.

The Dorado archive SHA-256 is copied from the supplied installer. The
installer disables TLS verification; this Dockerfile does not. Test the build
from the intended build host. If that environment has a real CA trust issue,
install the approved CA certificates or use an approved artifact mirror
rather than disabling TLS verification.

## Build

Run from this directory on an x86-64 build host with Docker and access to the
ONT download host:

```sh
docker build \
  --platform linux/amd64 \
  --tag nanopore-basecall:dorado-2.1.2-model-v5.2.0 \
  .
```

For production, pin the Python base image by digest after selecting and
approving the desired image, then publish this image to a registry that the
Kubernetes nodes can access. The cluster administrator may require a
different registry or image preload process.

## Run locally

The output directory must be new or empty. The account running the container
must be able to read POD5 input and write output. The image runs as numeric
UID/GID `10001:10001`; adjust that identity for the file server's ownership
and permissions.

```sh
mkdir -p /path/to/empty/output
docker run --rm \
  --gpus all \
  --mount type=bind,src=/path/to/completed-run/pod5,dst=/input,readonly \
  --mount type=bind,src=/path/to/empty/output,dst=/output \
  nanopore-basecall:dorado-2.1.2-model-v5.2.0 \
  --input-dir /input \
  --output-dir /output \
  --barcode-kit SQK-NBD114-24
```

Replace the barcode kit with the kit used for the run. `--model`,
`--device`, and `--dorado` can also be supplied. The default device is
`cuda:all`; the program does not silently fall back to CPU.

Output layout:

```text
/output/
  fastq/
    # Dorado demultiplex output, usually organized by barcode
  run-metadata.json
```

The BAM used between basecalling and demultiplexing is temporary and deleted
after a successful run. It is written under the output directory so temporary
storage capacity must be sufficient for the basecall BAM and FASTQ output at
the same time. The input directory must contain at least one `.pod5` file.

## Kubernetes integration notes

- Mount the staged POD5 directory read-only at a path such as `/input`.
- Mount a unique, persistent, writable output directory at `/output`.
- Request one GPU using the resource name and scheduling configuration
  provided by the cluster administrator; five cluster GPUs are a shared pool,
  not an allocation to one Job.
- Set `runAsUser` / `runAsGroup` to an identity permitted by the NFS export.
  Do not assume Kubernetes `fsGroup` overrides NFS server-side ownership or
  root-squash behavior.
- Use a Job completion deadline and retry policy appropriate to the expected
  run size. Do not place API keys or registry credentials in the image.
- For compatibility with legacy automators, a PVC may be mounted inside the
  container at `/mnt/nas2` regardless of the node-side mount path. The current
  entrypoint accepts explicit `/input` and `/output` paths instead.

## Validation and known limitations

Before using a full run:

1. Build the image and inspect the pinned base image and final image size.
2. Verify Dorado's version and model are available:

   ```sh
   docker run --rm --entrypoint dorado \
     nanopore-basecall:dorado-2.1.2-model-v5.2.0 --version
   ```

3. Run a small representative POD5 set with the actual GPU runtime and barcode
   kit.
4. Verify FASTQ contents, `run-metadata.json`, exit status, persistent output,
   and NFS write permissions in a Kubernetes Job.

This first image has no mapping metadata input. Metadata, minimap2, samtools,
and report generation belong to the subsequent basecalling-plus-mapping
workflow. The separate remote-system submitter is
[`../submit_basecall.py`](../submit_basecall.py); its requirements and usage
are documented in [`../README.md`](../README.md).
