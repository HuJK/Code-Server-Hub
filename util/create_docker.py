import os
import subprocess
import re
import sys
import itertools
import subprocess
import pathlib
import json
import shlex
from pathlib import Path

os.chdir(pathlib.Path(__file__).parent.resolve())

import engine_util
import user_cdi
import user_policy
engine = engine_util.get_engine()
engine_cmd = engine_util.engine_cmd()
if engine == "podman":
    import podman_idmap

username  = sys.argv[1]
sock_path = sys.argv[2]
envs_path = sys.argv[3]
password = sys.argv[4] if len(sys.argv) >=5 else input()
# this script is a sudo entrypoint for www-data: validate argv before use
username, sock_path, envs_path = engine_util.validate_untrusted_args(username, sock_path, envs_path)
if "\n" in password or "\r" in password:
    raise ValueError("invalid password string")
useruid = subprocess.Popen(["id", "-u", username], stdout=subprocess.PIPE).communicate()[0].decode("utf8")[:-1]
usergid = subprocess.Popen(["id", "-g", username], stdout=subprocess.PIPE).communicate()[0].decode("utf8")[:-1]
usergroupids = subprocess.Popen(["id", "-G", username], stdout=subprocess.PIPE).communicate()[0].decode("utf8").split()
usergroupnames = subprocess.Popen(["id", "-Gn", username], stdout=subprocess.PIPE).communicate()[0].decode("utf8").split()
usergroups = " ".join("{}:{}".format(gid, name) for gid, name in zip(usergroupids, usergroupnames))
homedir =  subprocess.Popen(["bash", "-c", "echo ~" + username], stdout=subprocess.PIPE).communicate()[0].decode("utf8")[:-1]
sock_fold = os.path.dirname(sock_path)

def makedirs_chmod(path, mode):
    # os.makedirs mode is masked by umask, chmod created dirs explicitly.
    # dirs are wx only (no listing): sock file names contain a secret
    missing = []
    p = path
    while p and not os.path.isdir(p):
        missing.append(p)
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    os.makedirs(path, exist_ok=True)
    for m in missing:
        os.chmod(m, mode)

makedirs_chmod(os.path.dirname(sock_path), 0o333)
makedirs_chmod(os.path.dirname(envs_path), 0o333)

mem_bytes = os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES')
shm_size = str(max(64,int( mem_bytes/(1024.**2)/2)))+"m"

def get_docker_version():
    try:
        result = subprocess.run(['docker', '--version'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if result.returncode == 0:
            version_output = result.stdout.strip()
            version_match = re.search(r'Docker version (\d+\.\d+\.\d+)', version_output)
            if version_match:
                version_str = version_match.group(1).split(".")
                version_int = [int(v) for v in version_str]
                return tuple(version_int)
            else:
                raise Exception("Error: Could not parse Docker version")
        else:
            raise Exception(f"Error: {result.stderr.strip()}")
    except FileNotFoundError:
        raise Exception("Error: Docker is not installed or not found in PATH")

docker_version = get_docker_version() if engine == "docker" else None

def mount_args(mounts):
    # mounts: [(host_path, container_path, mode)], mode in rw / ro / rro
    opts = {
        "rw": "type=bind,source={s},target={d}",
        "rro": "type=bind,readonly,source={s},target={d}",
        "ro": "type=bind,readonly,source={s},target={d}",
    }
    if engine == "docker" and docker_version >= (25,0,0):
        # docker >= 25 makes readonly recursive, ro keeps sub-mounts as they are
        opts["ro"] = "type=bind,readonly,bind-recursive=writable,source={s},target={d}"
    args = []
    for s, d, mode in mounts:
        args += ["--mount", opts[mode].format(s=s, d=d)]
    return args

# plumbing mounts owned by this script, not by the user policy
localtime_real = str(Path("/etc/localtime").resolve())
fixed_mounts = [("/etc/localtime", "/etc/localtime", "rro")]
if localtime_real != "/etc/localtime":
    fixed_mounts.append((localtime_real, localtime_real, "rro"))
fixed_mounts.append((envs_path, "/etc/code-server-hub/ENVSFILE", "rro"))

with open(envs_path,"w") as envsF:
    envsF.write("SOCKPATH=" + sock_path + "\n")
    envsF.write("USERNAME=" + username + "\n")
    envsF.write("USERUID=" + useruid + "\n")
    envsF.write("USERGID=" + usergid + "\n")
    envsF.write("USERGROUPS=" + shlex.quote(usergroups) + "\n")
    envsF.write("HOMEDIR=" + homedir + "\n")
    envsF.write("PASSWORD=" +  password + "\n")
    envsF.flush()

try:
    os.remove(sock_path)
except:
    pass


get_docker_image_name = subprocess.Popen(["python3 get_docker_image_name.py"], shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
image_name, errs = get_docker_image_name.communicate()
image_name = image_name.replace(b"\n",b"").decode("utf8")

# GPUs and data mounts come from conf_gpu.py / conf_storage.py, see
# util/user_policy.py. Preferred: one stable per-user CDI device, re-evaluated
# here on every start and resolved by the engine at every container start, so
# policy changes apply by restarting the container (util/user_cdi.py apply).
# Fallback when the engine has no CDI: fixed at container creation.
if user_cdi.ensure_user(username):
    policy_param = user_cdi.device_args(username)
else:
    user = user_policy.get_user(username)
    policy_param = mount_args(user_policy.get_mounts(user))
    if get_docker_image_name.returncode == 0:
        policy_param += engine_util.gpu_args(user_policy.get_gpus(user))

def run_command(command):
    print("$ " + " ".join(command), flush=True)
    subprocess.call(command, stderr=sys.stdout.buffer)
    print("", flush=True)

# rootful podman: constrain the container to a user namespace where only this
# user's own uid/gids are identity mapped, see util/podman_idmap.py
idmap_param = []
if engine == "podman" and podman_idmap.enabled():
    idmap_param = podman_idmap.idmap_args(useruid, usergid, usergroupids)

stopc = engine_cmd + ["stop" , "docker-"+username]
run_command(stopc)

stopc2 = ['sudo', '/etc/code-server-hub/util/close_docker.sh' , username]
run_command(stopc2)

runc = engine_cmd + ["run" ,"-it" ,"-d" , "--cap-add=SYS_PTRACE", "--security-opt", "seccomp=unconfined","--shm-size=" + shm_size , "--name" , "docker-"+username , "--hostname" , "docker-"+username ] + idmap_param + policy_param + [ "-v" , sock_fold+":"+sock_fold] + mount_args(fixed_mounts) +[image_name]
run_command(runc)

startc = engine_cmd + ["start" ,"docker-"+username]
run_command(startc)
