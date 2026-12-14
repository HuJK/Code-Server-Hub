#!/usr/bin/python3
# Resolve which container engine (docker or rootful podman) this host uses.
# The engine is recorded in config.json by install.sh; default is docker.
import os
import re
import json
import shutil
import subprocess

CONFIG_PATHS = [
    "/etc/code-server-hub/config.json",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "config.json"),
]

def get_config():
    for path in CONFIG_PATHS:
        if os.path.isfile(path):
            with open(path) as f:
                return json.load(f)
    return {}

def get_engine():
    engine = get_config().get("engine", "docker")
    if engine not in ("docker", "podman"):
        raise ValueError("config.json: unsupported engine: " + engine)
    return engine

def engine_cmd():
    engine = get_engine()
    if engine == "podman" and os.geteuid() != 0:
        # rootful podman: non-root callers go through sudo. podman may live in
        # /usr/bin (distro) or /usr/local/bin (static install), resolve by PATH
        return ["sudo", "-n", "podman"]
    return [engine]

# seccomp profile for user containers (both engines): moby's default profile
# plus personality(ADDR_NO_RANDOMIZE) so debuggers can disable ASLR; ptrace is
# allowed through --cap-add=SYS_PTRACE. config.json "seccomp": "default",
# "unconfined", or an absolute path to another profile
SECCOMP_DEFAULT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seccomp.json")

def seccomp_args():
    value = get_config().get("seccomp", "default") or "default"
    if value == "unconfined":
        return ["--security-opt", "seccomp=unconfined"]
    path = SECCOMP_DEFAULT if value == "default" else value
    if not os.path.isabs(path) or "," in path or not os.path.isfile(path):
        raise ValueError("config.json: seccomp must be default, unconfined or an existing absolute path: " + repr(value))
    return ["--security-opt", "seccomp=" + path]

SOCK_ROOT = "/etc/code-server-hub/sock/"
ENVS_ROOT = "/etc/code-server-hub/envs/"

def validate_untrusted_args(username, sock_path, envs_path):
    # create/close/delete_docker.py are sudo entrypoints for www-data, so
    # argv is untrusted: whitelist the username and confine both paths
    # (realpath also defeats symlink tricks inside the writable dirs)
    if not re.fullmatch(r"[a-zA-Z][0-9a-zA-Z]*", username):
        raise ValueError("invalid username: " + repr(username))
    sock_path = os.path.realpath(sock_path)
    envs_path = os.path.realpath(envs_path)
    if not sock_path.startswith(SOCK_ROOT):
        raise ValueError("sock path must be under " + SOCK_ROOT)
    if not envs_path.startswith(ENVS_ROOT):
        raise ValueError("envs path must be under " + ENVS_ROOT)
    return username, sock_path, envs_path

def normalize_gpu_value(value):
    # get_gpus() / legacy gpuuser.json value: "all", or a list of GPU indices / UUIDs
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        v = value.strip().strip('"').strip("'")
        if v == "all":
            return "all"
        # backward compat with the old docker --gpus syntax, e.g. "\"device=0,1\""
        if v.startswith("device="):
            v = v[len("device="):]
        return [g for g in v.split(",") if g != ""]
    raise ValueError("unsupported GPU value: " + repr(value))

def cdi_enabled():
    # podman >= 5 always resolves CDI names. docker needs >= 25 with the cdi
    # feature (on by default in recent releases), and must scan /etc/cdi
    # where util/user_cdi.py writes the per-user spec
    if get_engine() == "podman":
        return True
    try:
        r = subprocess.run(engine_cmd() + ["info", "--format", "{{json .CDISpecDirs}}"],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=60)
        dirs = json.loads(r.stdout.strip() or "null") if r.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False
    return isinstance(dirs, list) and "/etc/cdi" in dirs

def gpu_test_args():
    # candidate arg lists to check that containers can use the GPUs at all
    if shutil.which("nvidia-smi") is None:
        return []
    cands = []
    if cdi_enabled():
        cands.append(["--device", "nvidia.com/gpu=all"])
    if get_engine() == "docker":
        cands.append(["--gpus", "all"])
    return cands

def gpu_args(value):
    # static GPU args, fixed at container creation. Only used when the
    # per-user CDI device of util/user_cdi.py is unavailable
    gpus = normalize_gpu_value(value)
    if get_engine() == "podman":
        if gpus == "all":
            return ["--device", "nvidia.com/gpu=all"]
        args = []
        for g in gpus:
            args += ["--device", "nvidia.com/gpu={}".format(g)]
        return args
    if gpus == "all":
        return ["--gpus", "all"]
    if len(gpus) == 0:
        return []
    return ["--gpus", '"device={}"'.format(",".join(str(g) for g in gpus))]
