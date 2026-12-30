"""Download pinned ASR assets and optional evaluation fixture to external storage."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import urllib.request
import shutil
import tarfile
import tempfile

parser = argparse.ArgumentParser()
parser.add_argument("--with-fixture", action="store_true")
parser.add_argument("--model", choices=["sensevoice-int8", "paraformer-zh-int8", "whisper-tiny"], default=os.getenv("PA_SPEECH_MODEL", "sensevoice-int8"))
args = parser.parse_args()
root = Path(os.getenv("PA_STORAGE_ROOT", "/mnt/pa-data/rokid-pa"))
if "PA_STORAGE_ROOT" not in os.environ and not Path("/mnt/pa-data").is_mount():
    raise SystemExit("External drive unavailable; do not download to root/home implicitly")
root.mkdir(parents=True, exist_ok=True)
if not os.access(root, os.W_OK):
    raise SystemExit("Storage is not writable")
os.environ["TMPDIR"] = str(root / "tmp")
(root / "tmp").mkdir(exist_ok=True)
os.environ["HF_HOME"] = str(root / "cache/huggingface")
os.environ["HF_HUB_DISABLE_XET"] = "1"
if args.model == "whisper-tiny":
    manifest = json.loads(Path("contracts/speech-model.json").read_text())
    target = root / "models/whisper-tiny"
    valid = all((target / name).is_file() and hashlib.sha256((target / name).read_bytes()).hexdigest() == digest
                for name, digest in manifest["files"].items())
    if not valid:
        from huggingface_hub import snapshot_download
        snapshot_download(repo_id=manifest["repository"], revision=manifest["revision"],
            allow_patterns=list(manifest["files"]), local_dir=target, force_download=True)
    for name, digest in manifest["files"].items():
        assert hashlib.sha256((target / name).read_bytes()).hexdigest() == digest, name + " hash differs"
    print("Pinned local speech model verified")
else:
    contract = "speech-sensevoice-model.json" if args.model == "sensevoice-int8" else "speech-paraformer-model.json"
    manifest = json.loads((Path("contracts") / contract).read_text())
    target = root / "models" / manifest["directory"]
    def verified(directory):
        return all((directory / name).is_file() and hashlib.sha256((directory / name).read_bytes()).hexdigest() == digest
                   for name, digest in manifest["files"].items())
    if not verified(target):
        if shutil.disk_usage(root).free < 1536 * 1024 * 1024:
            raise SystemExit("Need 1.5 GiB free on selected storage for download and extraction")
        cache = root / "downloads"
        cache.mkdir(exist_ok=True)
        archive = cache / manifest["source"].rsplit("/", 1)[-1]
        if not archive.exists() or hashlib.sha256(archive.read_bytes()).hexdigest() != manifest["archive_sha256"]:
            partial = archive.with_suffix(archive.suffix + ".part")
            with urllib.request.urlopen(manifest["source"], timeout=60) as response, partial.open("wb") as output:
                total = 0
                while block := response.read(1024 * 1024):
                    total += len(block)
                    if total > 1024 * 1024 * 1024:
                        raise RuntimeError("ASR archive exceeds 1 GiB bound")
                    output.write(block)
            if hashlib.sha256(partial.read_bytes()).hexdigest() != manifest["archive_sha256"]:
                raise RuntimeError("ASR archive checksum differs")
            partial.replace(archive)
        with tempfile.TemporaryDirectory(dir=root / "tmp", prefix="speech-assets-") as staging:
            with tarfile.open(archive) as package:
                package.extractall(staging, filter="data")
            source = Path(staging) / archive.name.removesuffix(".tar.bz2")
            if not verified(source):
                raise RuntimeError("ASR model checksums differ")
            if target.exists():
                shutil.rmtree(target)
            target.parent.mkdir(exist_ok=True)
            source.rename(target)
    if not verified(target):
        raise RuntimeError("ASR model checksum validation failed")
    print("Pinned Chinese ASR model verified:", args.model)
    if args.with_fixture:
        fixture = target / "test_wavs/zh.wav"
        if fixture.exists():
            shutil.copyfile(fixture, root / "tmp/speech-zh.wav")
            print("Bundled Chinese ASR fixture prepared")
    raise SystemExit(0)
if args.with_fixture:
    import av
    import wave
    directory = root / "tmp"
    directory.mkdir(exist_ok=True)
    source = directory / "jfk.flac"
    if not source.exists():
        with urllib.request.urlopen("https://raw.githubusercontent.com/openai/whisper/main/tests/jfk.flac", timeout=20) as response:
            data = response.read(2 * 1024 * 1024 + 1)
        if len(data) > 2 * 1024 * 1024:
            raise RuntimeError("speech fixture exceeds expected size")
        source.write_bytes(data)
    with av.open(str(source)) as container, wave.open(str(directory / "jfk.wav"), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(16000)
        resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
        for frame in container.decode(audio=0):
            for converted in resampler.resample(frame):
                output.writeframes(converted.to_ndarray().tobytes())
        for converted in resampler.resample(None):
            output.writeframes(converted.to_ndarray().tobytes())
    print("Public-domain JFK speech fixture prepared")
