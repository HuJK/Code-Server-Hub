#!/bin/bash
set +e
cd /
rm -r /etc/code-server-hub || true
rm -r /etc/servstat || true
rm -r /etc/systemd/system/cshub-openresty.service || true
rm -r /etc/systemd/system/jupyterhub.service || true
rm -r /etc/systemd/system/serverstat.service || true
systemctl disable --now cshub-policy-watch   || true
rm -f /etc/systemd/system/cshub-policy-watch.service || true
rm -r /etc/systemd/system/initgpu.service    || true
rm -f /etc/cdi/code-server-hub.json           || true
rm -f /usr/share/containers/oci/hooks.d/50-code-server-hub-idmap.json || true
rm -r /var/lib/code-server-hub               || true

rm /etc/sudoers.d/code-server-hub || true

SUDOERS_FILE="/etc/sudoers"
LINE="www-data ALL=NOPASSWD: /etc/code-server-hub/util/close_docker.sh"
LINE_PODMAN="www-data ALL=NOPASSWD: /usr/bin/podman"

uninstall() {
    # Check if the line exists in sudoers
    if sudo grep -Fxq "$1" "$SUDOERS_FILE"; then
        # Remove the line from sudoers
        sudo sed -i "\|$1|d" "$SUDOERS_FILE"
        echo "Entry removed from sudoers."
    else
        echo "Entry does not exist in sudoers."
    fi
}
uninstall "$LINE"
uninstall "$LINE_PODMAN"