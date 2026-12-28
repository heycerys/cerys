#!/bin/sh
# Start her engine behind its one door (systemd/cerys-engine.service runs this; see docs/ENGINE.md). cerys-llama.service does the
# same with llama.cpp: its door is 127.0.0.1:8194, and CERYS_INNER_PORT says where it listens inside.
#
# The service runs in its own network namespace (PrivateNetwork=yes): nothing but a loopback interface, no route
# anywhere. systemd hands it the listening socket 127.0.0.1:8191 from cerys-engine.socket as fd 3; that socket
# was opened in the host's network, so it is the only way in. systemd-socket-proxyd takes fd 3 and forwards each
# connection to the engine on 127.0.0.1:8192 inside the private network. Then this script becomes the engine ("$@").
set -eu
if [ "${LISTEN_FDS:-0}" -ge 1 ]; then
    # The proxy is a new process: it gets its own LISTEN_PID, and not systemd's LISTEN_PIDFDID (which names this shell,
    # so sd_listen_fds() in the proxy would refuse the socket).
    LISTEN_FDS=1 /bin/sh -c 'unset LISTEN_PIDFDID LISTEN_FDNAMES; export LISTEN_PID=$$; exec /usr/lib/systemd/systemd-socket-proxyd 127.0.0.1:${CERYS_INNER_PORT:-8192}' &
else
    echo "cerys-engine: no door socket from systemd (start cerys-engine.socket); the engine is unreachable" >&2
fi
unset LISTEN_FDS LISTEN_PID LISTEN_FDNAMES LISTEN_PIDFDID
exec 3>&-
exec "$@"
