#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 ]]; then
    echo "Usage: $0 CONDA_PREFIX_PATH" >&2
    exit 2
fi

prefix="$(realpath -m "$1")"
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
environment_file="${script_dir}/environment.yml"
dorado_version="2.1.2"
dorado_model="dna_r10.4.1_e8.2_400bps_fast@v5.2.0"
dorado_platform="linux-x64"
dorado_sha256="f4ed83acfb75cf07ffe8a0fc78e26828fc911fcfc8177920be6104e1d0e02485"

if [[ -e "$prefix" ]]; then
    echo "Conda prefix already exists; refusing to overwrite: $prefix" >&2
    exit 1
fi

source /usr/share/lmod/lmod/init/bash
module load miniforge/1.0
command -v conda >/dev/null
command -v curl >/dev/null
command -v sha256sum >/dev/null
command -v tar >/dev/null

conda env create --prefix "$prefix" --file "$environment_file"

archive="dorado-${dorado_version}-${dorado_platform}.tar.gz"
download_url="https://cdn.oxfordnanoportal.com/software/analysis/${archive}"
temporary_directory="$(mktemp -d "${TMPDIR:-/tmp}/dorado-${dorado_version}.XXXXXX")"
trap 'rm -rf -- "$temporary_directory"' EXIT

curl \
    --fail \
    --location \
    --retry 5 \
    --retry-all-errors \
    --connect-timeout 30 \
    --output "${temporary_directory}/${archive}" \
    "$download_url"
echo "${dorado_sha256}  ${temporary_directory}/${archive}" | sha256sum --check -
mkdir "${temporary_directory}/extract"
tar -xzf "${temporary_directory}/${archive}" -C "${temporary_directory}/extract"

dorado_binary="$(
    find "${temporary_directory}/extract" \
        -type f \
        -path '*/bin/dorado' \
        -print \
        -quit
)"
if [[ -z "$dorado_binary" ]]; then
    echo "Dorado binary was not found in the downloaded archive" >&2
    exit 1
fi

dorado_root="${dorado_binary%/bin/dorado}"
install_directory="${prefix}/opt/ont/dorado/${dorado_version}"
mkdir -p "${prefix}/opt/ont/dorado" "${prefix}/models" "${prefix}/bin"
mv "$dorado_root" "$install_directory"
ln -s "$install_directory" "${prefix}/opt/ont/dorado/current"
ln -s "${prefix}/opt/ont/dorado/current/bin/dorado" "${prefix}/bin/dorado"

export PATH="${prefix}/bin:${PATH}"
export LD_LIBRARY_PATH="${prefix}/opt/ont/dorado/current/lib:${prefix}/lib${LD_LIBRARY_PATH:+:${LD_LIBRARY_PATH}}"
"${prefix}/bin/dorado" --version | grep --fixed-strings "$dorado_version"
"${prefix}/bin/dorado" download \
    --model "$dorado_model" \
    --models-directory "${prefix}/models"
test -n "$("${prefix}/bin/dorado" --version)"
test -d "${prefix}/models/${dorado_model}"

echo "Environment installed at: $prefix"
echo "Dorado version: $dorado_version"
echo "Dorado model: $dorado_model"
echo "Python and mapping dependencies installed from: $environment_file"
