#!/usr/bin/env python3
"""Install and check the local PP-OCRv6 worker in a Python environment."""

import argparse
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.request import urlopen


WORKER = Path(__file__).resolve().parents[1] / "assets/manual_lane/remote/ocr_frames.py"
# RapidAI/RapidOCR v3.10.0 ONNX model URLs and SHA-256 values from default_models.yaml.
MODEL_ROOT = "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv6"
MODELS = {
    "rec/PP-OCRv6_rec_tiny.onnx": "e16e242de5937ad92609223f19bc2aff3727ee40b095f996907c24749bad251b",
    "rec/PP-OCRv6_rec_small.onnx": "6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884",
    "det/PP-OCRv6_det_small.onnx": "090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f",
    "det/PP-OCRv6_det_tiny.onnx": "f42c0fbd294d95eac1a550e131b277dac97462c8025fa4b6c3cec1b7894bd3d5",
}
DRAW_TEST_FRAME = """
import sys
from PIL import Image, ImageDraw, ImageFont

image = Image.new("RGB", (640, 256), "white")
ImageDraw.Draw(image).text((64, 86), "OCR 123", fill="black", font=ImageFont.load_default(size=64))
image.save(sys.argv[1])
"""


def install_models(models_dir):
    models_dir.mkdir(parents=True, exist_ok=True)
    # Install the tiny detector last because its presence enables the single-environment fallback.
    for relative_url, expected in MODELS.items():
        target = models_dir / Path(relative_url).name
        if target.is_file():
            with target.open("rb") as installed:
                if hashlib.file_digest(installed, "sha256").hexdigest() == expected:
                    continue
        print(f"Downloading {target.name}", flush=True)
        with tempfile.NamedTemporaryFile(dir=models_dir, delete=False) as download:
            temporary = Path(download.name)
            try:
                with urlopen(f"{MODEL_ROOT}/{relative_url}", timeout=60) as response:
                    shutil.copyfileobj(response, download)
                download.close()
                with temporary.open("rb") as model:
                    if hashlib.file_digest(model, "sha256").hexdigest() != expected:
                        raise ValueError(f"SHA-256 mismatch for {target.name}")
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)


def self_check(python):
    with tempfile.TemporaryDirectory(prefix="autoslice-ocr-") as temp:
        frame = Path(temp) / "check.png"
        subprocess.run([python, "-I", "-B", "-c", DRAW_TEST_FRAME, frame], check=True)
        tiers = ("tiny", "small")
        requests = "\n".join(json.dumps({"model": tier, "frames": [{"id": "check", "t": 0, "path": str(frame)}]})
                             for tier in tiers)
        worker_env = {"PATH": os.defpath, "HOME": "/nonexistent", "OMP_NUM_THREADS": "2", "ORT_INTRA_OP_NUM_THREADS": "2"}
        result = subprocess.run([python, "-I", "-B", WORKER], env=worker_env, input=requests, text=True,
                                stdout=subprocess.PIPE, check=True, timeout=60)
        for tier, line in zip(tiers, result.stdout.splitlines(), strict=True):
            batch = json.loads(line)
            text = "".join(box["text"] for box in batch["frames"][0]["boxes"])
            if batch["engine"]["model"] != tier or "OCR123" not in "".join(text.upper().split()):
                raise ValueError(f"PP-OCRv6 {tier} self-check did not recognize OCR 123 (got {text!r})")
            print(f"PP-OCRv6 {tier}: offline self-check passed", flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    destination = parser.add_mutually_exclusive_group()
    destination.add_argument("--venv", type=Path, help="environment to use or create (default: current Python prefix)")
    destination.add_argument("--autoslice-base", type=Path, help="use or create venv-ocr under this runtime directory")
    parser.add_argument("--skip-pip", action="store_true", help="reuse installed Python dependencies")
    parser.add_argument("--dry-run", action="store_true", help="show the installation plan without making changes")
    args = parser.parse_args(argv)
    prefix = Path(sys.prefix).resolve()
    target = args.venv or (args.autoslice_base / "venv-ocr" if args.autoslice_base is not None else prefix)
    target = target.expanduser().resolve()
    python = Path(sys.executable) if target == prefix else target / "bin/python"
    pip = [python, "-I", "-B", "-m", "pip", "--isolated", "install", "-r", WORKER.with_name("requirements-ocr.txt")]
    create = not python.is_file()
    print(f"OCR Python: {python}\nModels: {target / 'models'}", flush=True)
    if args.dry_run:
        if create:
            print(f"Create environment: {target}")
        if not args.skip_pip:
            print(shlex.join(map(str, pip)))
        print("Install official PP-OCRv6 tiny and small models and run the offline worker self-check.")
        return 0

    try:
        if create:
            subprocess.run([sys.executable, "-I", "-B", "-m", "venv", target], check=True)
        if not args.skip_pip:
            has_pip = subprocess.run([python, "-I", "-B", "-m", "pip", "--version"], capture_output=True).returncode == 0
            if not has_pip:
                subprocess.run([python, "-I", "-B", "-m", "ensurepip", "--upgrade"], check=True)
            subprocess.run(pip, check=True)
        install_models(target / "models")
        self_check(python)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError) as exc:
        parser.exit(1, f"Local OCR setup failed: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
