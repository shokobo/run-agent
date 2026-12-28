# shokobo-agent with a stand-in for Claude Code. The volume is there to see it removed after a run.
ARG BASE
FROM $BASE
COPY claude /usr/local/sbin/claude
USER root
RUN chmod 755 /usr/local/sbin/claude
USER node
VOLUME /a-volume
