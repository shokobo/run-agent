# shokobo-agent with its own Claude Code, which talks to a stand-in for Anthropic's API in here.
ARG BASE
FROM $BASE
COPY stand-in-api claude /usr/local/sbin/
USER root
RUN chmod 755 /usr/local/sbin/stand-in-api /usr/local/sbin/claude
USER node
