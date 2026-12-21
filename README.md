[EN](https://github.com/HuJK/Code-Server-Hub/blob/master/README.md) | [中文](https://github.com/HuJK/Code-Server-Hub/blob/master/README_zh.md)

# Code-Server-Hub
I want to make code-server uses like jupyterhub, login at web browser without ssh into server and spawn a code-server instance

And it's so convenient, and I am the MIS personnel of my lab. So I wrote a installation script. But with the time passed, I added more and more function in this script....

# What is this?
[https://github.com/HuJK/Code-Server-Hub/blob/master/util/sites/README.md](https://github.com/HuJK/Code-Server-Hub/blob/master/util/sites/README.md)

## How this work
This is a nginx reverse proxy config which will try to authenticate user:password with linux pam module ,and try to execute command to spawn a code-server workspace by that user, and then proxy_pass to it.

# Installation guide

## Install with script(Ubuntu 18.04/20.04)

Actually this script is only a installation script, it's a one-click configuration script for training servers of our lab. 

Please install nvidia-driver before use this script and make sure ```nvidia-smi``` works properly if you have GPUs.

### interactive install , ask you (yes/no) in the installation process
```
wget https://raw.githubusercontent.com/HuJK/Code-Server-Hub/master/install.sh
chmod 755 install.sh 
sudo install.sh
```

#### For our lab , enable all features
```
wget https://raw.githubusercontent.com/HuJK/Code-Server-Hub/master/install.sh
chmod 755 install.sh 
sudo ./install.sh -hp=yes -hps=yes -pq=yes -st=yes -jph=yes -pip3=yes -c=yes -d=yes -de=yes -dn=yes -dp=yes
```
##### Paramaters description

|  paramater   | description  | port occupied|
|  ----  | ----  | --- |
|     | This project |8443|
| hp  | Replace homepage of nginx |80|
| hps | Enable https for homepage         |443|
| pq  | Install pwquality,force users to use strong passwords with libpam-pwquality<br/>Password requirement:at least one lower-case, upper-case, digit, and non-alphanumeric  <br/>minlen =8，usercheck and dictcheck enabled ||
| st  | Install [servstat backend](https://github.com/HuJK/servstat)<br />a web gui to check who is using the GPUs              |9989|
| jph | Install jupyterhub|18517,8001|
| pip3| Install python3-pip。it will be skipped if already installed. ||
| c   | Install [cockpit](https://github.com/cockpit-project/cockpit)                  |9090|
| d   | Install code-server-hub docker version. Use ```-d=podman``` to use rootful podman as container engine instead of docker. The chosen engine is recorded in ```/etc/code-server-hub/config.json``` |2087|
| de  | Install container engine (docker, or podman when ```-d=podman```)，it will be skipped if already installed. ||
| dn  | Install nvidia container support (CDI for both docker and podman)，it will be skipped if already installed. ||
| di  | Image for CPU-only hosts, e.g. ```-di=minimal```, stored in ```config.json``` as ```image.cpu```. Default: keep the configured one, ```standard``` on a fresh install. ||
| dp  | Install portainer，it will be skipped if already installed.     |9000|

#### Container engine config: config.json
The installer writes ```/etc/code-server-hub/config.json``` (local, not tracked by git, never overwritten by a re-install) to record which container engine and image are used:
```json
{
  "engine": "podman",
  "image": { "cpu": "standard", "gpu": null },
  "idmap": {
    "enable": true,
    "size": 1000000000,
    "offset": 1000000000,
    "passthrough_ranges": [[10000, 99999], [100000000, 999999999]]
  }
}
```
* ```engine```: ```docker``` or ```podman``` (rootful). All utility scripts (```util/engine.sh```, ```util/create_docker.py``` ...) read this file to decide which engine to call. Default is ```docker``` if the file is missing.
* ```image```: image for user containers. ```cpu``` is used when containers can't use a GPU, ```gpu``` when they can. A value containing ```/``` or ```:``` is a full image reference (e.g. ```myrepo/myimage:1.0```), anything else a tag of ```whojk/code-server-hub-docker```. Missing / ```null```: ```Dockerfile/versions.json``` decides, i.e. the ```basicML``` tag matching the host CUDA version on GPU hosts, ```minimal``` otherwise. Don't edit ```Dockerfile/versions.json``` itself: it is tracked by git and a local edit breaks ```upgrade.sh```'s ```git pull``` (```upgrade.sh``` migrates such an edit into ```config.json```).
* podman mode requires **podman >= 5.0**: older versions can't use idmapped mounts for our multi-extent uidmap and chown-copy the whole image once per user (slow first spawn + duplicated disk). If the installed podman is missing or too old, ```install.sh``` installs the distro package when apt offers podman >= 5 (Ubuntu 25.04+). Otherwise (e.g. Ubuntu 24.04 ships 4.9) it installs a pinned [podman-static](https://github.com/mgoltzsche/podman-static) release (bundled crun/conmon/netavark) to ```/usr/local``` and creates the ```podman.socket``` systemd unit; the version is pinned in ```PODMAN_STATIC_VERSION``` at the top of ```install.sh```, and it is not updated by apt or ```upgrade.sh```.
* ```seccomp```: seccomp profile of user containers, both engines. ```"default"``` (or missing): ```util/seccomp.json```, docker's default profile plus ```personality(ADDR_NO_RANDOMIZE)``` so debuggers can disable ASLR; with ```--cap-add=SYS_PTRACE``` gdb can attach and single step. It still blocks creating namespaces (nested user namespaces), ```mount```, ```bpf```, ```perf_event_open``` and other syscalls that need ```CAP_SYS_ADMIN```, the same on every host whatever ```kernel.apparmor_restrict_unprivileged_userns``` says. ```"unconfined"``` disables seccomp, an absolute path selects another profile. Applies to containers created afterwards.
* ```idmap```: podman only. Each container is started with ```--uidmap```/```--gidmap``` so that only the target user's own UID/GIDs inside ```passthrough_ranges``` are identity mapped; every other ID (including in-container root) is shifted by ```offset``` to a host range where no real account exists. So even root inside the container cannot access other users' files on shared mounts like ```/data```. Set ```"enable": false``` to disable. The maps are fixed when a container is created, so a precreate hook (```util/podman_idmap_hook.py```, installed to ```/usr/share/containers/oci/hooks.d/```) rebuilds the gid map from the user's current host groups at every container start: joining or leaving a group takes effect on the next restart, no recreate needed.

#### Security: docker mode vs podman mode
**For multiple users use podman mode (with ```idmap``` enabled). Use docker mode only for a single user or fully trusted users.**

* **docker mode: container root is host root (uid 0).** It keeps ```CAP_DAC_OVERRIDE```/```CAP_FOWNER```, so it ignores POSIX permissions and ACLs on every bind mount (```/data```, home directories), and with ```CAP_SETUID``` it can become any uid, so ACLs that grant "alice" can't tell alice from root pretending to be alice. Dropping those capabilities would also break installing packages inside the container. Files it writes on shared storage get whatever owner and mode it chooses: e.g. a setuid-root binary dropped into a home directory gives **host root** to whoever runs it on the host. ```userns-remap``` doesn't help: it is one mapping for the whole daemon and can't pass each user's own uid through.
* ACLs can't fix this. SELinux (MCS categories) could confine container root but is impractical on Ubuntu, works per category instead of per uid and needs every file relabeled. AppArmor can restrict container root to paths, but inside allowed paths root can still do anything.
* If you still run docker mode: mount ```/home``` and every other shared directory on the **host** with ```nosuid,nodev``` (```install.sh``` already does this for ```/data/local```). That is what stops the host escalation above. CDI mounts are also mounted ```nosuid,nodev``` inside the containers, but that only ignores setuid binaries and device nodes *inside* containers; it can't stop container root from creating them for use on the host. The non-CDI fallback (```--mount```) can't set these options.
* **podman mode:** each container gets its own user namespace where only the user's own uid/gids are identity mapped (```idmap``` above). Container root maps to an unprivileged host uid with no account, so the host kernel enforces normal POSIX permissions and ACLs on shared storage even against container root, and a setuid binary it creates is only setuid to that unprivileged uid. Root inside the container can still install anything in its own image.

#### Per user GPUs and mounts: conf_gpu.py / conf_storage.py
Which GPUs and host directories each user's container gets is site policy, so it lives outside git tracking, as two optional Python files evaluated as root:

| file (copy from) | function | returns |
|---|---|---|
| ```/etc/code-server-hub/conf_gpu.py``` (```example.conf_gpu.py```) | ```get_gpus(user)```<br>optional: ```watch_gpus(hub)```, ```restart_policy(change)```, ```notify_user(name, text)``` | ```"all"```, or a list of GPU indices / UUIDs (```[]``` = no GPU). See [GPU allocation push](#gpu-allocation-push-cshub-policy-watch) for the optional ones |
| ```/etc/code-server-hub/conf_storage.py``` (```example.conf_storage.py```) | ```get_mounts(user)``` | ```{"rw": [...], "ro": [...], "rro": [...]}```, entries ```"/path"``` or ```("/host", "/in/container")``` |

```user``` has ```.name .uid .gid .gids .groups .home .hostname .mirror_gpus```. It's plain Python, so the policy can look at groups, call an external scheduler API, etc. (see the examples).
```python
def get_gpus(user):
    if user.name == "hujk":
        return "all"
    if "cpuonly" in user.groups:
        return []
    return [0, 1, 2, 3, 5, 6, 7]
```
* ```rw```: read-write. ```ro```: read-only, sub-mounts keep their own mode (```/data``` ro but ```/data/local``` rw). ```rro```: recursively read-only. Missing host paths are skipped with a warning. ```/etc/localtime```, the sock folder and the envs file are always mounted.
* Missing file = default: all GPUs; ```rw``` ```/data/local``` + home, ```ro``` ```/data```. The legacy ```util/gpuuser.json``` / ```util/storageuser.json``` are still honoured by the default.
* The files must be owned by root and not group/world writable (as must ```/etc/code-server-hub```), otherwise they are refused. If a function raises, the container is not started.

**Changes apply without rebuilding images or restarting the daemon.** Each container is created with one stable per-user [CDI](https://github.com/cncf-tags/container-device-interface) device, ```--device code-server-hub.local/user=<username>```. ```util/user_cdi.py``` writes ```/etc/cdi/code-server-hub.json```, where that name expands to the user's GPUs and bind mounts, and docker / podman resolve CDI names every time a container starts. The policy of a user is evaluated again each time the hub starts their container; to push a change to running containers:
```bash
sudo python3 /etc/code-server-hub/util/user_cdi.py apply   # re-evaluate everyone, restart running containers as restart_policy() says
sudo python3 /etc/code-server-hub/util/user_cdi.py apply --user alice   # only alice
sudo python3 /etc/code-server-hub/util/user_cdi.py show    # current GPUs and mounts per user
```
By default a container is restarted when GPUs or mounts were taken away; additions apply at its next start (see ```restart_policy``` below). Other users are not affected. ```apply --no-restart``` lets changes take effect at each container's next start; add ```--refresh``` after a driver upgrade or GPU change (```initgpu.service``` also does this at boot). If a user's policy raises during ```apply```, that user keeps the previous allocation.
* podman mode: the NVIDIA CDI hooks (```nvidia-cdi-hook```) can't run inside the container's user namespace (they can't read the OCI bundle), so ```user_cdi.py``` runs them through ```util/cdi_userns_hook.py```, which enters the container's user + mount namespaces with ```nsenter```: they keep the container root's privileges only.
* Requires podman >= 5, or docker >= 25 with CDI enabled (default in recent releases; ```install.sh``` sets ```"features": {"cdi": true}``` in ```daemon.json```). Otherwise GPUs and mounts are fixed when the container is created.
* CDI mounts are not listed by ```docker inspect```, use ```user_cdi.py show```.
* Be careful with your own files in ```/etc/cdi``` / ```/var/run/cdi```: dockerd re-reads these dirs on every change, and some CDI parser bugs crash the **whole daemon** instead of rejecting the spec (docker 29.x panics on a one-character vendor or class name such as ```example.com/m```). Validate a spec before installing it, write it atomically (temp file not ending in ```.json```/```.yaml```, then ```mv```) as ```user_cdi.py``` does, and set ```"live-restore": true``` in ```daemon.json``` so containers keep running if dockerd dies.
* Containers created before this feature keep their fixed GPUs and mounts (```user_cdi.py show``` marks them ```legacy```): recreate them once with ```util/delete_docker.py```.
* A running container cannot change GPUs or mounts live; it must be restarted.

#### GPU allocation push: cshub-policy-watch
When the account system changes a user's GPUs, the service ```cshub-policy-watch``` (```util/policy_watch.py```, installed by ```install.sh```) applies it right away:

1. It runs ```watch_gpus(hub)``` from ```conf_gpu.py``` in the background. That function receives this host's allocations from the account system and hands them over with ```hub.snapshot({user: gpus, ...}, version)``` / ```hub.update(user, gpus, version)```. They are kept in ```/var/lib/code-server-hub/gpu-mirror.json``` and show up as ```user.mirror_gpus``` in ```get_gpus(user)```, at login too. If it raises or returns it is restarted with backoff; when ```conf_gpu.py``` changes ```hub.stopping``` is set, return soon after.
2. Changed users are re-evaluated (2 s debounce) and for each running container ```restart_policy(change)``` decides: ```None``` keeps it running (the change applies at the next start), ```0``` restarts now, ```N``` restarts after N seconds. If the allocation comes back before the grace period ends, the restart is cancelled; if the user restarted the container meanwhile, nothing is done. ```notify_user(name, text)``` is told about each step (default: log only).
3. Every 10 minutes all users are re-evaluated anyway, so missed pushes (host down, connection lost) still apply. Without ```watch_gpus``` only this periodic reconcile runs.
4. Group membership counts too (podman with ```idmap```): a container maps the groups its user was in when it started (the precreate hook ```util/podman_idmap_hook.py```), so a group taken away or joined only takes effect when it restarts. The service watches ```/etc/group``` and ```/etc/passwd``` (every 2 s) and re-evaluates everybody when they change, e.g. when the account system syncs them. Only groups inside ```passthrough_ranges``` count, the ones the container maps.

```change``` has ```.user .old_gpus .new_gpus .removed .added .old_mounts .new_mounts .mounts_removed .mounts_added .gids_removed .gids_added```. The default policy restarts at once when GPUs, mounts or groups were taken away and doesn't restart for additions:
```python
def restart_policy(change):
    if change.gids_removed:
        return 0          # out of a group: its files must not stay reachable
    if change.removed or change.mounts_removed:
        return 300        # 5 minutes to save a checkpoint
    return None           # "restart on any change": return 0 if change.added else None
```
Logs: ```journalctl -u cshub-policy-watch -f```.

**Protocol used by ```example.conf_gpu.py```** (HTTP long-poll, Python stdlib only). The host only identifies itself with its hostname: the account system only hands out information. **Serve it over https**: allocations coming from it are trusted, so a spoofed server could hand out GPUs.

| request | response |
|---|---|
| ```GET /gpus?host=<hostname>&user=<name>``` | ```{"gpus": [0, 1]}```: one user, used when the mirror doesn't know the user yet |
| ```GET /gpus?host=<hostname>&wait=50``` (no ```since```, or a ```since``` the server can't serve) | snapshot: ```{"version": 120, "users": {"alice": [0, 1], "bob": []}}```, right away |
| ```GET /gpus?host=<hostname>&since=120&wait=50``` | ```{"version": 121, "changes": {"alice": [0]}}``` as soon as something changed after version 120, or ```{"version": 120, "changes": {}}``` after ```wait``` seconds |

* ```gpus```: ```"all"```, or a list of GPU indices / UUIDs of **this host** (```[]``` = no GPU). ```null``` in ```changes``` drops the user from the mirror.
* ```version```: increases with every change. Updates older than the last version seen are ignored; a snapshot is always accepted, so restarting the server with a reset counter is fine.
* Users missing from a snapshot are dropped from the mirror; ```get_gpus``` then asks with ```&user=```.
* Any other transport (WebSocket, SSE, a message queue) works the same way: only ```watch_gpus``` changes.

### If you want to install at your own server, this is the paramater I suggest.
#### Minimal installatoin
```
sudo ./install.sh -hp=no -hps=no -pq=no -st=no -jph=no -pip3=no -c=no -d=no -de=no -dn=no -dp=no
```

Demo:
[https://cshub.hujk.org/200-panel.html](https://cshub.hujk.org/200-panel.html) 

user|passwd
----|---------------
root|DockerAtHeroku

#### Your own server，Normal version
```
sudo ./install.sh -hp=no -hps=no -pq=no -st=no -jph=yes -pip3=yes -c=yes -d=no -de=no -dn=no -dp=no
```

#### Multi user server，normal version + docker version + pwquality
```
sudo ./install.sh -hp=no -hps=no -pq=yes -st=no -jph=yes -pip3=yes -c=yes -d=yes -de=yes -dn=yes -dp=yes
```

than access your ip with port 8443(normal version) and 2087(docker version) with web browser.

## Manual install
dependences:
* nginx with lua and auth-pam module
* wget curl
* openssl
* git
* python3 python3-pip
* p7zip

Predefined functions in bash
```
function get_cpu_architecture()
{
    local cpuarch;
    cpuarch=$(uname -m)
    case $cpuarch in
         x86_64)
              echo "amd64";
              ;;
         aarch64)
              echo "arm64";
              ;;
         *)
              echo "Not supported cpu architecture: ${cpuarch}"  >&2
              exit 1
              ;;
    esac
}
cpu_arch=$(get_cpu_architecture)

if [ -f /etc/os-release ]; then
    . /etc/os-release
fi
```

Doenload files to /etc/code-server-hub
```
cd /etc
git clone --depth 1 https://github.com/HuJK/Code-Server-Hub.git code-server-hub
cd /etc/code-server-hub
```

Add nginx to shadow to make pam_module work and set permission to allow nginx read/write to following folder
```
usermod -aG shadow www-data
echo "###set permission###"
mkdir -p /etc/code-server-hub/.cshub
mkdir -p /etc/code-server-hub/envs
chmod -R 755 /etc/code-server-hub/.cshub
chmod -R 775 /etc/code-server-hub/util
chmod -R 773 /etc/code-server-hub/sock
chmod -R 770 /etc/code-server-hub/envs
chmod -R 700 /etc/code-server-hub/cert
chgrp shadow /etc/code-server-hub/envs
chgrp shadow /etc/code-server-hub/util/anime_pic
```

Generate self signed cert
```
echo "###generate self signed cert###"
echo "###You should buy or get a valid ssl certs           ###"
echo "###Now I generate a self singed certs in cert folder ###"
echo "###But you should replace it with valid a ssl certs  ###"
echo '###Remember update your cert for cockpit too!        ###'
echo '### cat ssl.pem ssl.key > /etc/cockpit/ws-certs.d/0-self-signed.cert###'
cd /etc/code-server-hub/cert
openssl genrsa -out ssl.key 2048
openssl req -new -x509 -key ssl.key -out ssl.pem -days 3650 -subj /CN=localhost
```

### Install normal version
dependences:
* tmux
* npm

Doenload latest code-server
```
cd /etc/code-server-hub
curl -L -s https://api.github.com/repos/cdr/code-server/releases/latest \
| grep "browser_download_url.*linux-${cpu_arch}.tar.gz" \
| cut -d : -f 2,3 \
| tr -d \" \
| wget -i - -O code-server.tar.gz
echo "###unzip code-server.tar.gz###"

rm -r /etc/code-server-hub/.cshub/* || true
tar xzvf code-server.tar.gz -C .cshub
mv .cshub/*/* .cshub/
rm code-server.tar.gz
```

Link config file to nginx
```
cd /etc/code-server-hub
ln -s /etc/code-server-hub/code            /etc/nginx/sites-available/code
ln -s ../sites-available/code              /etc/nginx/sites-enabled/code
```

Now, you can access ```https://[your_ip]:8443``` to access it.

### Docker version
dependences:
* docker

Choose one image from following list

|  image   |  description |
|  ----  | ----  | 
|  ```docker pull whojk/code-server-hub-docker:minimal```   | CPU only | 
|  ```docker pull whojk/code-server-hub-docker:standard```  | CPU only | 
|  ```docker pull whojk/code-server-hub-docker:basicML```   | GPU required | 

If you want to build your own image, follow this link [https://github.com/HuJK/Code-Server-Hub/tree/master/Dockerfile](https://github.com/HuJK/Code-Server-Hub/tree/master/Dockerfile)

Then set it in ```/etc/code-server-hub/config.json```, see ```image``` in [Container engine config](#container-engine-config-configjson):
```json
"image": { "cpu": "whojk/code-server-hub-docker:minimal", "gpu": "myrepo/my-ml-image:1.0" }
```

Link config file to nginx
```
cd /etc/code-server-hub
ln -s /etc/code-server-hub/code-hub-docker /etc/nginx/sites-available/code-hub-docker
ln -s ../sites-available/code-hub-docker   /etc/nginx/sites-enabled/code-hub-docker
```

Now, you can access ```https://[your_ip]:2087``` to access it.

