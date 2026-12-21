#!/bin/bash


HOMEPGE="NO"
HOMEPGE_SSL="NO"
LIBPWQUALITY="ASK"
SERVERSTAT="ASK"
JUPYTERHUB="ASK"
JUPYTERHUB_PIP3="ASK"
COCKPIT="ASK"
DOCKER="ASK"
DOCKER_INSTALL="ASK"
DOCKER_NVIDIA="ASK"
DOCKER_PORTAINER="ASK"
# image for CPU-only hosts, stored in config.json ("image.cpu"). Empty: keep
# the configured one, "standard" on a fresh install
DOCKER_IMAGE=""
# podman >= 5.0 is required: older containers/storage cannot use idmapped
# mounts for our multi-extent uidmap and chown-copies the whole image once per
# user. When no new-enough podman is installed, the distro package is used if
# apt offers >= 5 (Ubuntu 25.04+), otherwise this podman-static release.
PODMAN_STATIC_VERSION="v5.8.4"
PODMAN_MIN_MAJOR=5

for i in "$@"
do
case $i in
    -hp=*|--homepage=*)
    HOMEPGE="${i#*=}"
    shift
    ;;
    -hps=*|--homepage-ssl=*)
    HOMEPGE_SSL="${i#*=}"
    shift
    ;;
    -pq=*|--pwquality=*)
    LIBPWQUALITY="${i#*=}"
    shift
    ;;
    -st=*|--server-stat=*)
    SERVERSTAT="${i#*=}"
    shift
    ;;
    -jph=*|--jupyterhub=*)
    JUPYTERHUB="${i#*=}"
    shift
    ;;
    -pip3=*|--jupyterhub-pip3=*)
    JUPYTERHUB_PIP3="${i#*=}"
    shift
    ;;
    -c=*|--cockpit=*)
    COCKPIT="${i#*=}"
    shift
    ;;
    -d=*|--docker=*)
    DOCKER="${i#*=}"
    shift
    ;;
    -de=*|--docker-engine-install=*)
    DOCKER_INSTALL="${i#*=}"
    shift
    ;;
    -dn=*|--docker-nvidia=*)
    DOCKER_NVIDIA="${i#*=}"
    shift
    ;;
    -dp=*|--docker-portainer=*)
    DOCKER_PORTAINER="${i#*=}"
    shift
    ;;
    -di=*|--docker-image=*)
    DOCKER_IMAGE="${i#*=}"
    shift
    ;;
    *)
    ;;
esac
done

echo "Install homepage             = ${HOMEPGE}"
echo "Enable SSL for homepage      = ${HOMEPGE_SSL}"
echo "Install libpam-pwquality     = ${LIBPWQUALITY}"
echo "Install serverstat_backend   = ${SERVERSTAT}"
echo "Install jupyterhub           = ${JUPYTERHUB}"
echo "Install pip3 for jupyterhub  = ${JUPYTERHUB_PIP3}"
echo "Install cockpit              = ${COCKPIT}"
echo "Install docker version       = ${DOCKER} (yes/no/podman)"
echo "Install container engine     = ${DOCKER_INSTALL}"
echo "Install nvidia support       = ${DOCKER_NVIDIA}"
echo "Install portainer            = ${DOCKER_PORTAINER}"
echo "Docker image for code-server = ${DOCKER_IMAGE:-(keep config.json, standard if unset)}"

sleep 5

# Decide whether we should touch nginx at all
TOUCH_NGINX="NO"

# If either homepage or homepage-ssl requested, we would normally touch nginx
if [[ $HOMEPGE =~ [yY].* ]] || [[ $HOMEPGE_SSL =~ [yY].* ]]; then
    TOUCH_NGINX="YES"
fi

# Extra safety check:
# If 80/443 is already in use AND nginx config dir doesn't exist,
# force TOUCH_NGINX=NO and ignore hp/hps (avoid stomping other web servers).
PORT_IN_USE="NO"
if ss -ltn 2>/dev/null | awk '{print $4}' | grep -Eq '(:80$|:443$)'; then
    PORT_IN_USE="YES"
fi

if [[ "${PORT_IN_USE}" == "YES" ]] && [[ ! -d /etc/nginx/sites-available ]]; then
    echo "Detected port 80/443 already in use, but /etc/nginx/sites-available is missing."
    echo "Assuming nginx is not present and another web server is running. Will NOT touch nginx."
    TOUCH_NGINX="NO"
    HOMEPGE="NO"
    HOMEPGE_SSL="NO"
fi

echo "Touch nginx (install/config/enable) = ${TOUCH_NGINX}"
echo "Install homepage                    = ${HOMEPGE}"
echo "Enable SSL for homepage             = ${HOMEPGE_SSL}"

set -e
apt-get update

echo "###install dependanse phase###"
echo "Install dependances"
# Only install nginx-related packages if we plan to touch nginx
if [[ "${TOUCH_NGINX}" == "YES" ]]; then
    apt-get install -y nginx
fi
apt-get install -y ca-certificates socat jq coreutils
apt-get install -y tmux libncurses-dev htop wget sudo curl vim openssl git libpcre3-dev libssl-dev perl make build-essential curl libpam0g-dev jq
apt-get install -y python3 python3-pip python3-dev p7zip-full libffi-dev


function get_cpu_architecture()
{
    local cpuarch;
    cpuarch=$(uname -m)
    case $cpuarch in
         x86_64)  echo "amd64";;
         aarch64) echo "arm64";;
         *) echo "Not supported cpu architecture: ${cpuarch}"  >&2; exit 1;;
    esac
}
cpu_arch=$(get_cpu_architecture)

if [ -f /etc/os-release ]; then
    . /etc/os-release
fi

echo "###doenload files###"
cd /etc

set +e
git clone --depth 1 https://github.com/HuJK/Code-Server-Hub.git code-server-hub
cd /etc/code-server-hub
set -e

echo "###add nginx to shadow to make pam_module work###"
# NOTE: this is only meaningful if nginx is installed; harmless otherwise
usermod -aG shadow www-data

echo "###set permission###"
mkdir -p /etc/code-server-hub/.cshub
mkdir -p /etc/code-server-hub/envs
mkdir -p /var/log/code-server-hub/
chmod -R 755 /etc/code-server-hub/.cshub
chmod -R 775 /etc/code-server-hub/util
chmod -R 773 /etc/code-server-hub/sock
chmod -R 770 /etc/code-server-hub/envs
chmod -R 700 /etc/code-server-hub/cert
chown www-data /var/log/code-server-hub
chgrp shadow /etc/code-server-hub/envs
chgrp shadow /etc/code-server-hub/util/anime_pic
ln -s /etc/code-server-hub/code            /etc/code-server-hub/util/openresty/conf/sites-enabled/code.conf

# www-data may only run the predefined entrypoints as root, see the script
bash /etc/code-server-hub/util/install_sudoers.sh

cd /etc/code-server-hub

echo "###doenload latest code-server###"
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

echo "###generate self signed cert###"
echo "###You should buy or get a valid ssl certs           ###"
echo "###Now I generate a self singed certs in cert folder ###"
echo "###But you should replace it with valid a ssl certs  ###"
echo '###Remember update your cert for cockpit too!        ###'
echo '### cat ssl.pem ssl.key > /etc/cockpit/ws-certs.d/0-self-signed.cert###'
cd /etc/code-server-hub/cert
openssl genrsa -out ssl.key 2048
openssl req -new -x509 -key ssl.key -out ssl.pem -days 3650 -subj /CN=localhost

# Only ask/install homepage stuff if nginx is allowed to be touched
if [[ "${TOUCH_NGINX}" == "YES" ]]; then
    if [[ ! $HOMEPGE =~ [yYnN].* ]]; then
        read -p "Do you want to install homepage(yes/no)? " HOMEPGE
    fi
    if [[ $HOMEPGE =~ [yY].* ]]; then
        set +e
        mv /var/www/html/index.nginx-debian.html   /var/www/html/index.nginx-debian.html.bak
        ln -s /etc/code-server-hub/util/sites/index_page_nodocker.html /var/www/html/index.nginx-debian.html
        set -e
    fi
fi

echo "###Compiel and install openresty###"
NGINX_VERSION=1.29.2.5
wget https://openresty.org/download/openresty-$NGINX_VERSION.tar.gz
tar -xvf openresty-$NGINX_VERSION.tar.gz
git clone https://github.com/sto/ngx_http_auth_pam_module
cd openresty-$NGINX_VERSION/
./configure -j2 --add-module=../ngx_http_auth_pam_module --with-pcre-jit \
    --prefix=/etc/code-server-hub/util/openresty/build \
    --conf-path=/etc/code-server-hub/util/openresty/conf/nginx.conf

make
make install

ln -s /etc/code-server-hub/util/openresty/conf/cshub-openresty.service  /etc/systemd/system/cshub-openresty.service

# Only touch nginx config if nginx is allowed to be touched
if [[ "${TOUCH_NGINX}" == "YES" ]]; then
    if ! grep -q -e  "^[^#]*listen 443 ssl" /etc/nginx/sites-available/default; then
        while true; do
            echo "=========================================================================="
            if [[ ! $HOMEPGE_SSL =~ [yYnN].* ]]; then
                read -p "Do you want enable ssl encryption on your nginx config /etc/nginx/sites-available/default ? (Yes/No/Abort)" HOMEPGE_SSL
            fi

            case $HOMEPGE_SSL in
                [Yy]* )
                    sed -i.bak "/^[^#]*listen 80.*/a\  listen 443 ssl;\n  listen [::]:443 ssl;\n  ssl_certificate '/etc/code-server-hub/cert/ssl.pem';\n  ssl_certificate_key '/etc/code-server-hub/cert/ssl.key';" /etc/nginx/sites-available/default
                    break;;
                [Nn]* )
                    echo "Skipped"
                    break;;
                [Aa]* )
                    echo "Aborted"
                    exit;;
                * ) echo "Please answer yes or no.";;
            esac
        done
    fi
else
    echo "Skipping nginx install/config because HOMEPGE=NO and HOMEPGE_SSL=NO"
fi

# libpam-pwquality
if [[ ! $LIBPWQUALITY =~ [yYnN].* ]]; then
    read -p "Do you want to force users to use strong passwords with libpam-pwquality(yes/no)? " LIBPWQUALITY
fi
if [[ $LIBPWQUALITY =~ [yY].* ]]; then
    apt-get install -y libpam-pwquality
    cp /etc/code-server-hub/util/pwquality.conf /etc/security/pwquality.conf
    mkdir -p /usr/share/dict
    wget https://raw.githubusercontent.com/danielmiessler/SecLists/refs/heads/master/Passwords/Common-Credentials/xato-net-10-million-passwords.txt -O /usr/share/dict/10-million-password-list-top-1000000.txt
    create-cracklib-dict /usr/share/dict/10-million-password-list-top-1000000.txt
fi

# Cockpit
if [[ ! $COCKPIT =~ [yYnN].* ]]; then
    read -p "Do you want to install cockpit at 9090 now(yes/no)? " COCKPIT
fi
if [[ $COCKPIT =~ [yY].* ]]; then
    set +e
    apt-get install -y -t bionic-backports cockpit cockpit-pcp
    apt-get install -y cockpit cockpit-pcp
    set -e
fi

# Jupyterhub
if [[ ! $JUPYTERHUB =~ [yYnN].* ]]; then
    read -p "Do you want to install jupyterhub at port 8000(yes/no)? " JUPYTERHUB
fi
if [[ $JUPYTERHUB =~ [yY].* ]]; then
    { pip3 -V; } || {
        echo "=========================================================================="
        while true; do
            if [[ ! $JUPYTERHUB_PIP3 =~ [yYnN].* ]]; then
                read -p "pip3 has problem, trying to fix now?? (Yes/No/Abort)" JUPYTERHUB_PIP3
            fi
            case $JUPYTERHUB_PIP3 in
                [Yy]* )
                    apt purge -y python3-pip
                    wget https://bootstrap.pypa.io/get-pip.py
                    python3 get-pip.py
                    break;;
                [Aa]* ) echo "Aborted"; exit;;
                [Nn]* ) echo "Skipped"; break;;
                * ) echo "Please answer yes or no or abort.";;
            esac
        done
    }
    set +e
    wget -O- https://raw.githubusercontent.com/HuJK/Code-Server-Hub/master/install_jupyterhub.sh | bash
    set -e
fi

# serverstat
if [[ ! $SERVERSTAT =~ [yYnN].* ]]; then
    read -p "Do you want to serverstat-backend(yes/no)? " SERVERSTAT
fi
if [[ $SERVERSTAT =~ [yY].* ]]; then
    cd /etc
    git clone https://github.com/HuJK/servstat.git servstat
    cd servstat/backend
    bash install.sh
fi

# Docker version
if [[ ! $DOCKER =~ [yYnNpP].* ]]; then
    read -p "Do you want to install docker version of code-server-hub at port 2087(yes/no/podman)? " DOCKER
fi
if [[ $DOCKER =~ [yYpP].* ]]; then
    # container engine: "docker", or rootful "podman" when -d=podman
    ENGINE="docker"
    if [[ $DOCKER =~ ^[pP].* ]]; then
        ENGINE="podman"
    fi
    echo "Container engine = ${ENGINE}"
    # config.json holds local settings (not tracked by git): never overwrite it
    if [ ! -f /etc/code-server-hub/config.json ]; then
        cp /etc/code-server-hub/example.config.json /etc/code-server-hub/config.json
    fi
    tmp_cfg=$(mktemp)
    jq --arg e "$ENGINE" '.engine = $e' /etc/code-server-hub/config.json > "$tmp_cfg" && mv "$tmp_cfg" /etc/code-server-hub/config.json
    chmod 644 /etc/code-server-hub/config.json

    mkdir -p /data/local
    chmod 777 /data/local
    export FSTAB_SECURE='/data/local /data/local                                                none nosuid,nodev,bind 0 0'
    grep -qxF "${FSTAB_SECURE}" /etc/fstab || echo "${FSTAB_SECURE}" >> /etc/fstab

    podman_apt_candidate() {
        # candidate version of the distro podman package, empty if none
        # (|| true: grep exits 1 on "(none)", which would abort under set -e)
        apt-cache policy podman 2>/dev/null | awk '/Candidate:/ {print $2}' | grep -v '(none)' || true
    }

    install_podman() {
        local cand
        cand=$(podman_apt_candidate)
        # compare the upstream version: an epoch ("1:4.9") would sort above 5.0
        if [[ -n $cand ]] && dpkg --compare-versions "${cand#*:}" ge "${PODMAN_MIN_MAJOR}.0"; then
            echo "Installing podman ${cand} from apt"
            apt-get install -y podman crun
            hash -r
            podman --version
        else
            echo "apt offers podman ${cand:-(none)}, need >= ${PODMAN_MIN_MAJOR}: installing podman-static ${PODMAN_STATIC_VERSION}"
            install_podman_static
        fi
        if grep -qsE "^[[:space:]]*mount_program" /etc/containers/storage.conf 2>/dev/null; then
            echo "WARNING: /etc/containers/storage.conf sets mount_program (fuse-overlayfs):"
            echo "         this disables idmapped mounts and podman will copy the whole image once per user."
        fi
    }

    install_podman_static() {
        # podman has no official upstream apt repo like docker's (the OBS
        # kubic Ubuntu repo is discontinued), so install the pinned static
        # release which bundles a matching crun/conmon/netavark/pasta
        local tarname="podman-linux-${cpu_arch}"
        wget -O "/tmp/${tarname}.tar.gz" "https://github.com/mgoltzsche/podman-static/releases/download/${PODMAN_STATIC_VERSION}/${tarname}.tar.gz"
        local tmpd
        tmpd=$(mktemp -d)
        tar -xzf "/tmp/${tarname}.tar.gz" -C "$tmpd"
        # remove the distro podman so PATH and systemd units point to one version.
        # purge, not remove: on remove the package's postrm masks podman.socket
        # and podman.service, which then also blocks the static install's units
        apt-get purge -y podman 2>/dev/null || true
        systemctl unmask podman.socket podman.service 2>/dev/null || true
        cp -r "$tmpd/${tarname}/usr" /
        # take only missing config files from the bundle's etc. NEVER copy its
        # storage.conf: it forces mount_program=fuse-overlayfs (rootless
        # tuning), which disables native-overlay idmapped mounts and brings
        # back the copy-whole-image-per-user behaviour
        mkdir -p /etc/containers
        if [ ! -f /etc/containers/policy.json ]; then
            cp "$tmpd/${tarname}/etc/containers/policy.json" /etc/containers/policy.json
        fi
        if [ ! -f /etc/containers/containers.conf ]; then
            cp "$tmpd/${tarname}/etc/containers/containers.conf" /etc/containers/containers.conf
        fi
        rm -rf "$tmpd" "/tmp/${tarname}.tar.gz"
        hash -r
        podman --version
    }

    ENGINE_NEED_INSTALL="no"
    if [[ $ENGINE == "podman" ]]; then
        if hash podman 2>/dev/null; then
            podman_major=$(podman --version | grep -oE '[0-9]+' | head -1)
            if [[ ${podman_major:-0} -ge ${PODMAN_MIN_MAJOR} ]]; then
                echo "$(podman --version) installed, skip podman auto install"
            else
                echo "$(podman --version) is too old: podman >= ${PODMAN_MIN_MAJOR} is required,"
                echo "older versions copy the whole image once per user (no idmapped mount support for multi-extent uidmap)."
                ENGINE_NEED_INSTALL="yes"
            fi
        else
            ENGINE_NEED_INSTALL="yes"
        fi
    else
        if hash docker 2>/dev/null; then
            echo "Docker installed, skip docker auto install"
        else
            ENGINE_NEED_INSTALL="yes"
        fi
    fi

    if [[ $ENGINE_NEED_INSTALL == "yes" ]]; then
        echo "=========================================================================="
        while true; do
            if [[ ! $DOCKER_INSTALL =~ [yYnN].* ]]; then
                read -p "${ENGINE} not detected or too old. Dou you want to install ${ENGINE} now? (Yes/No/Abort)" DOCKER_INSTALL
            fi
            case $DOCKER_INSTALL in
                [Yy]* )
                    if [[ $ENGINE == "podman" ]]; then
                        install_podman
                    else
                        apt-get install -y apt-transport-https ca-certificates curl gnupg-agent software-properties-common
                        curl https://get.docker.com | bash
                        apt-get update
                        apt-get install -y docker-ce docker-ce-cli containerd.io
                    fi
                    break;;
                [Nn]* ) echo "Skipped"; break;;
                [Aa]* ) echo "Aborted"; exit;;
                * ) echo "Please answer yes or no or abort.";;
            esac
        done
    fi
    if [[ $ENGINE == "podman" ]]; then
        # resolve short image names (whojk/... , nvidia/cuda) to docker hub
        # like docker does; podman ships with no unqualified-search registry
        mkdir -p /etc/containers/registries.conf.d
        if ! grep -RqsE "^[[:space:]]*unqualified-search-registries" /etc/containers/registries.conf /etc/containers/registries.conf.d/ 2>/dev/null; then
            echo 'unqualified-search-registries = ["docker.io"]' > /etc/containers/registries.conf.d/10-docker-hub.conf
        fi
        # prefer the crun bundled with the static install (a distro crun may be
        # too old for the OCI spec podman 5 emits) and fall back to the distro
        # one for the apt install; log to files because the static conmon is
        # built without journald support
        mkdir -p /etc/containers/containers.conf.d
        cat > /etc/containers/containers.conf.d/50-code-server-hub.conf <<EOF
[containers]
log_driver = "k8s-file"

[engine]
runtime = "crun"

[engine.runtimes]
crun = ["/usr/local/bin/crun", "/usr/bin/crun"]
EOF
        # refresh each user container's gid map from the user's current host
        # groups at every start (util/podman_idmap_hook.py). The static podman
        # reads hooks only from /usr/share/containers/oci/hooks.d by default
        mkdir -p /usr/share/containers/oci/hooks.d
        install -m 644 /etc/code-server-hub/util/podman-idmap-hook.json /usr/share/containers/oci/hooks.d/50-code-server-hub-idmap.json

        # podman.socket provides the docker-compatible API used by portainer.
        # www-data does not need any group/sudo access to the engine itself:
        # it can only run the entrypoints from util/install_sudoers.sh
        # The static install ships no systemd units, create them if missing.
        if ! systemctl list-unit-files podman.socket 2>/dev/null | grep -q "^podman.socket"; then
            PODMAN_BIN=$(command -v podman)
            cat > /etc/systemd/system/podman.service <<EOF
[Unit]
Description=Podman API Service
Requires=podman.socket
After=podman.socket
Documentation=man:podman-system-service(1)

[Service]
Delegate=true
Type=exec
KillMode=process
ExecStart=${PODMAN_BIN} system service

[Install]
WantedBy=default.target
EOF
            cat > /etc/systemd/system/podman.socket <<EOF
[Unit]
Description=Podman API Socket
Documentation=man:podman-system-service(1)

[Socket]
ListenStream=%t/podman/podman.sock
SocketMode=0660

[Install]
WantedBy=sockets.target
EOF
            systemctl daemon-reload
        fi
        systemctl enable --now podman.socket || true
    fi

    # Portainer ...
    ENGINE_SOCK="/var/run/docker.sock"
    if [[ $ENGINE == "podman" ]]; then
        ENGINE_SOCK="/run/podman/podman.sock"
    fi
    has_portainer=$(${ENGINE} container ls -a | grep portainer) || true
    PASSWORD=""
    if [ -z "$has_portainer" ]; then
        echo "=========================================================================="
        while true; do
            if [[ ! $DOCKER_PORTAINER =~ [yYnN].* ]]; then
                read -p "Do you want install portainer(a web based docker gui) at port 9000 now? (Yes/No)" DOCKER_PORTAINER
            fi
            case $DOCKER_PORTAINER in
                [Yy]* )
                    ${ENGINE} run -d -p 9000:9443 \
                        --name portainer --restart always \
                        -v ${ENGINE_SOCK}:/var/run/docker.sock \
                        -v portainer_data:/data \
                        -v /etc/letsencrypt:/etc/letsencrypt \
                        -v /etc/code-server-hub/cert/:/etc/code-server-hub/cert/ \
                        portainer/portainer \
                        --ssl \
                        --sslcert /etc/code-server-hub/cert/ssl.pem \
                        --sslkey  /etc/code-server-hub/cert/ssl.key
                    echo "=========================================================================="
                    PASSWORD=`date +%s|md5sum|base64|head -c 12`
                    echo "Your username:password for portainer is admin:${PASSWORD} Login at https://$(wget -qO- https://ifconfig.me/):9000"
                    echo "Generated password are store at ~/.ssh/portainer_pwd.txt"
                    mkdir -p ~/.ssh
                    chmod 600 ~/.ssh
                    echo "admin:${PASSWORD}" > ~/.ssh/portainer_pwd.txt
                    n=1
                    until [ $n -ge 16 ]; do
                        echo "Trying to set password ${PASSWORD} for cockpit, attemp ${n}"
                        curl 'https://127.0.0.1:9000/api/users/admin/init' --data-binary '{"Username":"admin","Password":"'"${PASSWORD}"'"}' --insecure && break
                        n=$((n + 1))
                        sleep 1
                    done
                    break;;
                [Nn]* ) echo "Skipped"; break;;
                * ) echo "Please answer yes or no.";;
            esac
        done
    fi

    # Nvidia container support through CDI for both engines: each user's
    # container gets a per-user CDI device (util/user_cdi.py) resolved at every
    # container start, so GPU allocation changes need no image rebuild and no
    # daemon restart
    if hash nvidia-smi 2>/dev/null; then
        { ${ENGINE} run --rm --device nvidia.com/gpu=all nvidia/cuda:11.8.0-base-ubuntu22.04 nvidia-smi &&
          echo "Nvidia container support (CDI) installed, skip autoinstall"; } || {
            echo "=========================================================================="
            while true; do
                if [[ ! $DOCKER_NVIDIA =~ [yYnN].* ]]; then
                    read -p "Nvidia container support not detected. Dou you want to install it now? (Yes/No/Abort)" DOCKER_NVIDIA
                fi
                case $DOCKER_NVIDIA in
                    [Yy]* )
                        curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | sudo gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg \
                          && curl -s -L https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list | \
                            sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' | \
                            sudo tee /etc/apt/sources.list.d/nvidia-container-toolkit.list
                        if [[ $ENGINE == "podman" ]]; then
                            sudo apt-get update && sudo apt-get install -y nvidia-container-toolkit
                        else
                            sudo apt-get update && sudo apt-get install -y nvidia-container-toolkit nvidia-container-runtime
                        fi
                        echo 'ACTION=="add", DEVPATH=="/bus/pci/drivers/nvidia", RUN+="/usr/bin/nvidia-ctk system 	create-dev-char-symlinks --create-all"' > /lib/udev/rules.d/71-nvidia-dev-char.rules
                        ln -sf /etc/code-server-hub/util/initgpu.service  /etc/systemd/system/initgpu.service
                        systemctl daemon-reload
                        systemctl enable --now initgpu
                        mkdir -p /etc/cdi
                        nvidia-ctk cdi generate --output=/etc/cdi/nvidia.yaml
                        if [[ $ENGINE == "docker" ]]; then
                            # cgroupfs: keep GPU access across systemctl daemon-reload
                            # features.cdi: needed by docker 25-27, default on in newer releases
                            daemon_json="/etc/docker/daemon.json"
                            [ -s "$daemon_json" ] || echo '{}' > "$daemon_json"
                            tmp_file=$(mktemp)
                            jq '."exec-opts" = ["native.cgroupdriver=cgroupfs"] | .features.cdi = true' "$daemon_json" > "$tmp_file" && mv "$tmp_file" "$daemon_json"
                            chmod 644 "$daemon_json"
                            echo "Updated $daemon_json"
                            systemctl restart docker
                        fi
                        break;;
                    [Aa]* ) echo "Aborted"; exit;;
                    [Nn]* ) echo "Skipped"; break;;
                    * ) echo "Please answer yes or no or abort.";;
                esac
            done
        }
        python3 /etc/code-server-hub/util/user_cdi.py generate --refresh || echo "WARNING: failed to generate per-user CDI spec"
        ${ENGINE} pull $(python3 /etc/code-server-hub/util/get_docker_image_name.py)
    else
        echo "Nvidia driver not found, skip nvidia container support autoinstall"
        # the CPU image choice goes to config.json, never to the tracked
        # Dockerfile/versions.json (a local edit there breaks git pull)
        tmp_cfg=$(mktemp)
        if [[ -n $DOCKER_IMAGE ]]; then
            jq --arg i "$DOCKER_IMAGE" '.image.cpu = $i' /etc/code-server-hub/config.json > "$tmp_cfg"
        else
            jq '.image.cpu //= "standard"' /etc/code-server-hub/config.json > "$tmp_cfg"
        fi
        mv "$tmp_cfg" /etc/code-server-hub/config.json
        chmod 644 /etc/code-server-hub/config.json
        ${ENGINE} pull $(python3 /etc/code-server-hub/util/get_docker_image_name.py)
    fi

    # applies pushed / periodic policy changes (util/policy_watch.py)
    ln -sf /etc/code-server-hub/util/cshub-policy-watch.service /etc/systemd/system/cshub-policy-watch.service
    systemctl daemon-reload
    systemctl enable --now cshub-policy-watch || echo "WARNING: failed to start cshub-policy-watch"

    cd /etc/code-server-hub
    ln -s /etc/code-server-hub/code-hub-docker            /etc/code-server-hub/util/openresty/conf/sites-enabled/code-hub-docker.conf
    if [[ $HOMEPGE =~ [yY].* ]] && [[ $DOCKER =~ [yYpP].* ]]; then
        set +e
        rm /var/www/html/index.nginx-debian.html
        ln -s /etc/code-server-hub/util/sites/index_page.html /var/www/html/index.nginx-debian.html
        set -e
    fi
fi

echo "###restart services###"
# Only enable/start nginx if we touched nginx
if [[ "${TOUCH_NGINX}" == "YES" ]]; then
    systemctl enable --now nginx
else
    echo "Skipping nginx service enable/start"
fi

# cockpit/openresty are independent; keep behavior
systemctl enable --now cockpit.socket
systemctl enable --now cshub-openresty

if [ "${PASSWORD}" != "" ]; then
    echo "Your username:password for portainer is admin:${PASSWORD} Login at https://$(wget -qO- https://ifconfig.me/):9000"
    echo "Generated password are store at ~/.ssh/portainer_pwd.txt"
fi
exit 0
