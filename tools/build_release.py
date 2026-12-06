# SPDX-License-Identifier: Apache-2.0
"""Build and validate one non-publishing release-candidate artifact set."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile


ROOT = Path(__file__).resolve().parents[1]


def require(value, reason):
    if not value:
        raise SystemExit(reason)


def run(*args, env=None, capture=False, cwd=ROOT):
    result = subprocess.run(
        [str(arg) for arg in args],
        cwd=cwd,
        env=env,
        capture_output=capture,
        text=True,
    )
    require(result.returncode == 0, (
        "command_failed: "
        + " ".join(str(arg) for arg in args)
        + ("" if capture else "")
        + (("\n" + result.stdout + result.stderr) if capture else "")
    ))
    return result.stdout.strip() if capture else None


def sha256(path):
    value = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def version():
    pyproject = (ROOT / "pyproject.toml").read_text()
    module = (ROOT / "src/meshticulum/__init__.py").read_text()
    project = re.search(r'(?m)^version = "([^"]+)"$', pyproject)
    package = re.search(r'(?m)^__version__ = "([^"]+)"$', module)
    require(project is not None and package is not None, "version_missing")
    require(project.group(1) == package.group(1), "version_mismatch")
    require("dev" not in project.group(1), "development_version_cannot_be_released")
    return project.group(1)


def git(*args, capture=True):
    return run("git", *args, capture=capture)


def clean_export(destination):
    archive = destination.parent / (destination.name + ".tar")
    git("archive", "--format=tar", "--output", archive, "HEAD", capture=False)
    destination.mkdir()
    with tarfile.open(archive) as source:
        source.extractall(destination, filter="data")
    archive.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source-date-epoch", type=int)
    parser.add_argument("--skip-tests", action="store_true")
    args = parser.parse_args()

    require((ROOT / ".git").exists(), "release_build_requires_git_checkout")
    require(git("status", "--porcelain") == "", "release_build_requires_clean_worktree")
    candidate_version = version()
    commit = git("rev-parse", "HEAD")
    epoch = int(git("show", "-s", "--format=%ct", "HEAD")) if args.source_date_epoch is None \
        else args.source_date_epoch
    require(0 <= epoch <= 0xFFFFFFFF, "invalid_source_date_epoch")
    output = args.output.absolute()
    require(not output.exists(), "release_output_already_exists")
    output.mkdir(parents=True, mode=0o755)

    env = os.environ.copy()
    env["SOURCE_DATE_EPOCH"] = str(epoch)
    env["PYTHONHASHSEED"] = "0"
    env.pop("PYTHONPATH", None)

    if not args.skip_tests:
        run(sys.executable, "-m", "pytest", "-q", env=env)
    run(sys.executable, "tools/verify_frozen_flow.py", env=env)
    run(sys.executable, "tools/check_repository_boundary.py", env=env)
    run(sys.executable, "tools/check_public_history.py", env=env)
    run(sys.executable, "tools/check_docs.py", env=env)
    run(sys.executable, "tools/check_website.py", env=env)
    run(sys.executable, "tools/verify_benchmark_report.py", env=env)

    with tempfile.TemporaryDirectory(prefix="meshticulum-release-") as temporary:
        builds = []
        raw_wheel_hashes = []
        raw_sdist_hashes = []
        for index in range(2):
            source = Path(temporary) / f"source-{index}"
            clean_export(source)
            raw = Path(temporary) / f"raw-{index}"
            raw.mkdir()
            run(sys.executable, "-m", "build", "--no-isolation", "--outdir", raw,
                env=env, cwd=source)
            wheels = sorted(raw.glob("*.whl"))
            sdists = sorted(raw.glob("*.tar.gz"))
            require(len(wheels) == 1 and len(sdists) == 1, "unexpected_release_build_output")
            require(wheels[0].name == f"meshticulum-{candidate_version}-py3-none-any.whl",
                    "wheel_version_mismatch")
            require(sdists[0].name == f"meshticulum-{candidate_version}.tar.gz",
                    "sdist_version_mismatch")
            normalized_wheel = Path(temporary) / f"normalized-{index}.whl"
            normalized_sdist = Path(temporary) / f"normalized-{index}.tar.gz"
            run(sys.executable, ROOT / "tools/normalize_wheel.py",
                wheels[0], normalized_wheel,
                "--source-date-epoch", str(epoch), env=env)
            run(sys.executable, ROOT / "tools/normalize_sdist.py", sdists[0],
                normalized_sdist,
                "--source-date-epoch", str(epoch), env=env)
            raw_wheel_hashes.append(sha256(wheels[0]))
            raw_sdist_hashes.append(sha256(sdists[0]))
            builds.append((normalized_wheel, normalized_sdist))
        require(len(set(sha256(path[0]) for path in builds)) == 1,
                "normalized_wheel_not_reproducible")
        require(len(set(sha256(path[1]) for path in builds)) == 1,
                "normalized_sdist_not_reproducible")
        wheel = output / f"meshticulum-{candidate_version}-py3-none-any.whl"
        normalized = output / f"meshticulum-{candidate_version}.tar.gz"
        wheel.write_bytes(builds[0][0].read_bytes())
        normalized.write_bytes(builds[0][1].read_bytes())
        run(sys.executable, "tools/check_repository_boundary.py",
            "--wheel", wheel, "--sdist", normalized, env=env)

        rebuilt = Path(temporary) / "wheel-from-sdist"
        rebuilt.mkdir()
        sdist_source = Path(temporary) / "sdist-source"
        sdist_source.mkdir()
        with tarfile.open(normalized) as source:
            source.extractall(sdist_source, filter="data")
        projects = list(sdist_source.iterdir())
        require(len(projects) == 1 and (projects[0] / "pyproject.toml").is_file(),
                "unexpected_normalized_sdist_layout")
        rebuilt_raw = Path(temporary) / "wheel-from-sdist-raw"
        rebuilt_raw.mkdir()
        run(sys.executable, "-m", "build", "--wheel", "--no-isolation",
            "--outdir", rebuilt_raw, env=env, cwd=projects[0])
        rebuilt_wheels = sorted(rebuilt_raw.glob("*.whl"))
        require(len(rebuilt_wheels) == 1, "unexpected_sdist_wheel_output")
        rebuilt_normalized = rebuilt / "wheel.whl"
        run(sys.executable, ROOT / "tools/normalize_wheel.py", rebuilt_wheels[0],
            rebuilt_normalized, "--source-date-epoch", str(epoch), env=env)
        require(sha256(rebuilt_normalized) == sha256(wheel),
                "sdist_rebuilt_wheel_mismatch")

    artifacts = []
    for path in (wheel, normalized):
        artifacts.append({
            "name": path.name,
            "bytes": path.stat().st_size,
            "sha256": sha256(path),
        })
    firmware_lock = ROOT / "firmware/meshticulum-bench/inputs.lock.json"
    transport_spec = ROOT / "src/meshticulum/transport/SPEC.json"
    manifest = {
        "schema": "meshticulum.release-candidate.v1",
        "project": "meshticulum",
        "version": candidate_version,
        "source_commit": commit,
        "source_date_epoch": epoch,
        "python": sys.version.split()[0],
        "artifacts": artifacts,
        "raw_wheel_sha256": raw_wheel_hashes,
        "raw_sdist_sha256": raw_sdist_hashes,
        "clean_exports": 2,
        "normalized_wheels_identical": True,
        "normalized_sdists_identical": True,
        "sdist_rebuilt_wheel_identical": True,
        "firmware_inputs_sha256": sha256(firmware_lock),
        "transport_spec_sha256": sha256(transport_spec),
        "publication_authorized": False,
        "physical_acceptance": False,
        "generated_at_epoch": epoch,
    }
    manifest_path = output / "RELEASE_MANIFEST.json"
    manifest_path.write_text(
        json.dumps(manifest, sort_keys=True, indent=2) + "\n",
        encoding="ascii",
    )
    checksums = output / "SHA256SUMS"
    checksums.write_text(
        "".join(f"{sha256(path)}  {path.name}\n" for path in (wheel, normalized, manifest_path)),
        encoding="ascii",
    )
    print(json.dumps({
        "output": str(output),
        "version": candidate_version,
        "source_commit": commit,
        "artifacts": artifacts,
        "manifest_sha256": sha256(manifest_path),
        "checksums_sha256": sha256(checksums),
    }, sort_keys=True))


if __name__ == "__main__":
    main()
