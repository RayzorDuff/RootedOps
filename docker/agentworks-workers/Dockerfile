# One AgentWorks worker: the pinned Omnigent native host running as one unprivileged account (#335).
FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
ARG ACCOUNT
ARG UID
ARG GID
ARG OMNIGENT_VERSION=0.24.0

RUN apt-get update \
 && apt-get install -y --no-install-recommends bubblewrap ca-certificates git gh openssh-client tmux \
 && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir uv==0.9.5 \
 && uv venv /opt/omnigent \
 && OMNIGENT_SKIP_WEB_UI=true uv pip install --python /opt/omnigent/bin/python \
      "git+https://github.com/omnigent-ai/omnigent.git@v${OMNIGENT_VERSION}"

# The same broker client and launcher a host worker runs, from the same commit as the broker.
COPY scripts/omnigent_github_client.py scripts/omnigent_github_host.py scripts/omnigent_gh_access.py \
     /usr/local/libexec/rootedops-github/
RUN chmod 0755 /usr/local/libexec/rootedops-github/*.py \
 && ln -s omnigent_github_client.py /usr/local/libexec/rootedops-github/git-credential-rootedops \
 && mkdir /usr/local/libexec/rootedops-github/shims \
 && ln -s ../omnigent_github_client.py /usr/local/libexec/rootedops-github/shims/gh \
 && ln -s /usr/local/libexec/rootedops-github/omnigent_github_client.py /usr/local/bin/rootedops-workspace

# Same name, UID and home path as on the host: the broker identifies callers by UID and matches
# workspaces by path, and provider sign-ins and session identities stay where they are.
RUN groupadd --gid "${GID}" "${ACCOUNT}" \
 && useradd --uid "${UID}" --gid "${GID}" --home-dir "/home/${ACCOUNT}" --no-create-home \
      --shell /bin/bash "${ACCOUNT}"
USER ${UID}:${GID}
WORKDIR /home/${ACCOUNT}
ENTRYPOINT ["/opt/omnigent/bin/python", "-P", "/usr/local/libexec/rootedops-github/omnigent_github_host.py"]
