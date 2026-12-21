#!/bin/bash
cd /etc/code-server-hub
# migrate: old install.sh picked the CPU image by editing the tracked
# Dockerfile/versions.json, which makes git pull fail once upstream changes
# it. Move that choice to config.json and restore the file
if ! git diff --quiet -- Dockerfile/versions.json 2>/dev/null; then
    cpu_image=$(jq -r '."0" // empty' Dockerfile/versions.json 2>/dev/null)
    [ -f config.json ] || echo '{}' > config.json
    if [ -n "$cpu_image" ] && [ -z "$(jq -r '.image.cpu // empty' config.json)" ]; then
        tmp_cfg=$(mktemp)
        jq --arg i "$cpu_image" '.image.cpu = $i' config.json > "$tmp_cfg" && mv "$tmp_cfg" config.json
        echo "Moved CPU image choice (${cpu_image}) from Dockerfile/versions.json to config.json"
    fi
    chmod 644 config.json
    git checkout -- Dockerfile/versions.json
fi
git pull --no-edit
export image_name=$(python3 util/get_docker_image_name.py)

echo $image_name

# www-data may only run the predefined entrypoints as root, see the script
bash /etc/code-server-hub/util/install_sudoers.sh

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

ENGINE="docker"
if [ -f /etc/code-server-hub/config.json ]; then
    ENGINE_CFG=$(jq -r '.engine // empty' /etc/code-server-hub/config.json 2>/dev/null)
    if [ -n "$ENGINE_CFG" ] && [ "$ENGINE_CFG" != "null" ]; then
        ENGINE="$ENGINE_CFG"
    fi
fi
if hash $ENGINE 2>/dev/null; then
    echo "$ENGINE installed, update container image"
    echo $ENGINE pull $image_name
    $ENGINE pull $image_name
fi

# podman: refresh each user container's gid map at every start (util/podman_idmap_hook.py)
if [[ $ENGINE == "podman" ]]; then
    mkdir -p /usr/share/containers/oci/hooks.d
    install -m 644 /etc/code-server-hub/util/podman-idmap-hook.json /usr/share/containers/oci/hooks.d/50-code-server-hub-idmap.json
fi

# per-user CDI spec (util/user_cdi.py): re-evaluate conf_gpu.py /
# conf_storage.py for every user. initgpu.service links into this repo,
# reload in case the unit changed
systemctl daemon-reload || true
python3 /etc/code-server-hub/util/user_cdi.py generate --refresh || echo "WARNING: failed to generate per-user CDI spec"
# policy watch service (docker version installs only)
if [ -f /etc/code-server-hub/config.json ] && hash $ENGINE 2>/dev/null; then
    ln -sf /etc/code-server-hub/util/cshub-policy-watch.service /etc/systemd/system/cshub-policy-watch.service
    systemctl daemon-reload || true
    systemctl enable cshub-policy-watch || true
    systemctl restart cshub-policy-watch || echo "WARNING: failed to restart cshub-policy-watch"
fi
if [[ $ENGINE == "docker" ]] && hash docker 2>/dev/null && ! docker info --format '{{json .CDISpecDirs}}' 2>/dev/null | grep -q '/etc/cdi'; then
    echo "NOTE: docker CDI is disabled, GPUs and mounts stay fixed per container. To change them without"
    echo "      recreating containers, set '\"features\": {\"cdi\": true}' in /etc/docker/daemon.json"
    echo "      (docker >= 25) and restart docker once."
fi
/etc/code-server-hub/util/openresty/build/bin/openresty -s reload
