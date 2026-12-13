#!/usr/bin/python3
# Print the image for user containers. Exit 0 if containers can use the GPUs
# (create_docker.py then adds GPU args in its non-CDI fallback), else 1.
#
# Site choice lives in config.json (not tracked by git):
#   "image": {"cpu": "standard", "gpu": null}
# a value with "/" or ":" is a full image reference, anything else a tag of
# IMAGE_REPO. Missing / null: Dockerfile/versions.json decides, i.e. the
# CUDA-matched basicML tag on GPU hosts and its "0" entry on CPU hosts.
import os
import re
import sys
import json
import shutil
import pathlib
import subprocess

os.chdir(pathlib.Path(__file__).parent.resolve())

import engine_util

IMAGE_REPO = "whojk/code-server-hub-docker"
IMAGE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:@-]*")


def image_ref(value):
    if not isinstance(value, str) or not IMAGE_RE.fullmatch(value):
        raise ValueError("config.json image: invalid image {!r}".format(value))
    if "/" in value or ":" in value:
        return value
    return IMAGE_REPO + ":" + value


def version_key(v):
    return tuple(int(x) for x in v.split("."))


def gpu_usable():
    for gpu_test_args in engine_util.gpu_test_args():
        gpu_test_cmd = engine_util.engine_cmd() + ["run", "--rm"] + gpu_test_args + ["nvidia/cuda:11.8.0-base-ubuntu22.04", "nvidia-smi"]
        outs, _ = subprocess.Popen(gpu_test_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE).communicate()
        if len(outs) > 0:
            return True
    return False


def host_cuda_version():
    if shutil.which("nvidia-smi") is None:
        return None
    outs, _ = subprocess.Popen(["nvidia-smi"], stdout=subprocess.PIPE, stderr=subprocess.PIPE).communicate()
    m = re.search(r"CUDA Version:\s*([0-9.]+)", outs.decode("utf8", "replace"))
    return m.group(1) if m else None


def main():
    image_cfg = engine_util.get_config().get("image") or {}
    with open("../Dockerfile/versions.json") as f:
        versions = json.load(f)

    if gpu_usable():
        if image_cfg.get("gpu"):
            print(image_ref(image_cfg["gpu"]))
            return 0
        cuda = host_cuda_version()
        if cuda is not None:
            for v in sorted((v for v in versions if v != "0"), key=version_key, reverse=True):
                if version_key(cuda) >= version_key(v):
                    print(image_ref(versions[v]))
                    return 0
    print(image_ref(image_cfg.get("cpu") or versions["0"]))
    return 1


if __name__ == "__main__":
    sys.exit(main())
