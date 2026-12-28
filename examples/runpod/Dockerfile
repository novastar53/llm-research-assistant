# Example SSH worker. Supply the experiment environment through remote.toml.
FROM ubuntu:24.04
COPY --from=ghcr.io/astral-sh/uv:0.5.20 /uv /usr/local/bin/uv
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates git openssh-server python3 python3-venv rsync tmux \
    && rm -rf /var/lib/apt/lists/* /etc/ssh/ssh_host_* \
    && mkdir -p /run/sshd /root/.ssh && chmod 700 /root/.ssh
ENV NVIDIA_VISIBLE_DEVICES=all NVIDIA_DRIVER_CAPABILITIES=compute,utility
EXPOSE 22
COPY start.sh /usr/local/bin/start-worker
CMD ["/bin/sh", "/usr/local/bin/start-worker"]
