# shokobo-agent: what every agent's container holds, and the container that closes its network too. x86-64 only.
#
# Every download has a fixed version. Debian's packages come from its archive as of one day, where
# apt checks their signatures; the rest is checked against the hash or the commit here. To raise a
# version, change it together with its hash. Written for Docker's old builder too: no BuildKit syntax.
FROM node:24-trixie-slim@sha256:fc3d17e5f2086c620cceb5410af6a7b1e44e6e3079865fbd991101784c896fe6

ARG DEBIAN_DAY=20261218T000000Z
RUN sed -i -E "s#http://deb.debian.org/(debian|debian-security)\$#http://snapshot.debian.org/archive/\1/${DEBIAN_DAY}#" \
      /etc/apt/sources.list.d/debian.sources \
 && ! grep -r '^URIs:.*deb.debian.org' /etc/apt \
 && apt-get -o Acquire::Check-Valid-Until=false -o Acquire::Retries=5 update \
 && apt-get -o Acquire::Retries=5 install -y --no-install-recommends \
      ca-certificates curl git jq less nftables openssh-client openssl procps python3 python3-venv ripgrep unzip xz-utils \
 && rm -rf /var/lib/apt/lists/*

# From npm's package for this platform, by the hash in npm's registry. It is one program.
ARG CLAUDE_CODE=2.1.358
ARG CLAUDE_CODE_SHA512=849ceaecafa85b02d901ee95969080be4d961376502b26f34af7811376bef550f920240792873e279c2ed5a89a6c9b9369f308987112f62f4241823a2df17528
RUN curl -fsSL --retry 3 -o /tmp/claude.tgz \
      "https://registry.npmjs.org/@anthropic-ai/claude-code-linux-x64/-/claude-code-linux-x64-${CLAUDE_CODE}.tgz" \
 && echo "${CLAUDE_CODE_SHA512}  /tmp/claude.tgz" | sha512sum -c - \
 && tar -xzf /tmp/claude.tgz -C /tmp && install -m 755 /tmp/package/claude /usr/local/bin/claude \
 && rm -rf /tmp/claude.tgz /tmp/package

# By the hash in the release's own list.
ARG GH=2.108.0
ARG GH_SHA256=09e70fd99387e52be0194131aafbac111d3404970ccc0a936f77654bba5f691e
RUN curl -fsSL --retry 3 -o /tmp/gh.tgz "https://github.com/cli/cli/releases/download/v${GH}/gh_${GH}_linux_amd64.tar.gz" \
 && echo "${GH_SHA256}  /tmp/gh.tgz" | sha256sum -c - \
 && mkdir /opt/gh && tar -xzf /tmp/gh.tgz -C /opt/gh --strip-components=1 "gh_${GH}_linux_amd64/bin/gh" && rm /tmp/gh.tgz

# Google publishes no SHA-256 for a version: this one was taken from the file, whose MD5 was the one
# that Google's storage gives.
ARG GCLOUD=596.0.0
ARG GCLOUD_SHA256=766c7843bb19bbdad8699531532af6a7d30b7b39709a245529f92b3410fc4ea8
RUN curl -fsSL --retry 3 -o /tmp/gcloud.tgz \
      "https://storage.googleapis.com/cloud-sdk-release/google-cloud-cli-${GCLOUD}-linux-x86_64.tar.gz" \
 && echo "${GCLOUD_SHA256}  /tmp/gcloud.tgz" | sha256sum -c - \
 && tar -xzf /tmp/gcloud.tgz -C /opt --no-same-owner && rm /tmp/gcloud.tgz \
 && ln -s /opt/google-cloud-sdk/bin/gcloud /usr/local/bin/gcloud

# The Zulip server for Claude Code. git checks the commit's content; requirements.txt has a hash for
# each package it needs, and for what builds it.
ARG ZULIPMCP_COMMIT=153cd47e88607f8177a960caa8f3f85329824545
COPY requirements.txt /tmp/requirements.txt
RUN python3 -m venv /opt/zulipmcp \
 && /opt/zulipmcp/bin/pip install --no-cache-dir --disable-pip-version-check --only-binary :all: --require-hashes -r /tmp/requirements.txt \
 && git init -q /tmp/zulipmcp && cd /tmp/zulipmcp \
 && git fetch -q --depth 1 https://github.com/zulip/zulipmcp.git "$ZULIPMCP_COMMIT" \
 && git -c advice.detachedHead=false checkout -q "$ZULIPMCP_COMMIT" \
 && /opt/zulipmcp/bin/pip install --no-cache-dir --disable-pip-version-check --no-deps --no-build-isolation . \
 && ln -s /opt/zulipmcp/bin/zulipmcp /usr/local/bin/zulipmcp \
 && cd / && rm -rf /tmp/zulipmcp /tmp/requirements.txt

# The checkout belongs to another user than the agent, which git refuses unless told.
RUN git config --system safe.directory /checkout \
 && git config --system credential.https://github.com.helper /usr/local/bin/git-login

# No update of itself, none of the connectors of the account whose login is used, and no questions.
ENV DISABLE_AUTOUPDATER=1 ENABLE_CLAUDEAI_MCP_SERVERS=false CLOUDSDK_CORE_DISABLE_PROMPTS=1 GIT_TERMINAL_PROMPT=0 LANG=C.UTF-8

# chmod: a checkout made under a strict umask has them closed to the agent's user.
COPY close-network start-agent find-unsaved hand-over gh git-login /usr/local/bin/
RUN cd /usr/local/bin && chmod 755 close-network start-agent find-unsaved hand-over gh git-login
USER node
