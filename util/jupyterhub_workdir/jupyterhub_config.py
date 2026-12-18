import os
VENV_PATH = '/etc/code-server-hub/util/jupyterhub_workdir/venv'
c.JupyterHub.port = 18517
# Use the node/configurable-http-proxy installed in the venv by nodeenv,
# so the hub never falls back to a system-wide nodejs. Older installs have
# no venv (system-wide configurable-http-proxy): keep the default for them
_venv_proxy = [
    VENV_PATH + '/bin/node',
    VENV_PATH + '/lib/node_modules/configurable-http-proxy/bin/configurable-http-proxy',
]
if all(os.path.exists(p) for p in _venv_proxy):
    c.ConfigurableHTTPProxy.command = _venv_proxy
# /run is emptied at boot: a pid file left in the workdir by an unclean
# shutdown can name an unrelated process after the reboot, and the hub then
# treats it as its old proxy
c.ConfigurableHTTPProxy.pid_file = '/run/jupyterhub-proxy.pid'
c.JupyterHub.ssl_key = '/etc/code-server-hub/cert/ssl.key'
c.JupyterHub.ssl_cert = '/etc/code-server-hub/cert/ssl.pem'
c.Spawner.default_url = '/lab'
c.Spawner.environment = {
    "JUPYTER_CONFIG_DIR": lambda spawner: f"/etc/code-server-hub/util/jupyterhub_workdir/jupyter_conf/{spawner.user.name}",
}
c.FileContentsManager.checkpoints_kwargs = {'root_dir': '/tmp/jupyter_checkpoints'}
# No PAM sessions: JupyterHub opens them in the hub process, so pam_systemd
# moved the hub into the first user's session scope (ending that session
# killed the hub and every server) and pam_limits put that user's limits on
# the hub. The limits are applied per server instead, see pam_limits.py.
c.PAMAuthenticator.open_sessions = False

import sys
sys.path.insert(0, '/etc/code-server-hub/util/jupyterhub_workdir')
import pam_limits
from jupyterhub.spawner import LocalProcessSpawner


class LimitsSpawner(LocalProcessSpawner):
    def make_preexec_fn(self, name):
        drop_to_user = super().make_preexec_fn(name)
        import pwd
        pw = pwd.getpwnam(name)
        limits = pam_limits.limits_for(name, os.getgrouplist(name, pw.pw_gid))

        def preexec():
            pam_limits.apply(limits)   # still root: may also raise limits
            drop_to_user()
        return preexec


c.JupyterHub.spawner_class = LimitsSpawner
c.Authenticator.allow_all = True
