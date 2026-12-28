#!/bin/sh
set -eu
umask 077
test -n "${PUBLIC_KEY:-}"
printf '%s\n' "$PUBLIC_KEY" > /root/.ssh/authorized_keys
ssh-keygen -A
exec /usr/sbin/sshd -D -e -o PermitRootLogin=prohibit-password \
    -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no \
    -o AllowAgentForwarding=no -o AllowTcpForwarding=no
