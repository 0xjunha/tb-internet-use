FROM golang:1.23-bookworm AS gobuild
COPY probe/gofetch.go /src/gofetch.go
RUN cd /src && CGO_ENABLED=0 go build -o /gofetch gofetch.go

FROM gcc:10-bullseye AS cbuild
COPY probe/cstatic.c /src/cstatic.c
RUN gcc -O2 -static -o /cstatic /src/cstatic.c

FROM node:22-bookworm-slim AS node

FROM python:3.12-bookworm
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm
COPY probe/ /opt/probe/
COPY --from=gobuild /gofetch /opt/probe/bin/gofetch
COPY --from=cbuild /cstatic /opt/probe/bin/cstatic
# Trust the fake internet's throwaway CA (system store, pip, node).
RUN cp /opt/probe/ca.crt /usr/local/share/ca-certificates/netlog-pilot.crt && update-ca-certificates >/dev/null
ENV PIP_CERT=/etc/ssl/certs/ca-certificates.crt \
    NODE_EXTRA_CA_CERTS=/opt/probe/ca.crt \
    PIP_DISABLE_PIP_VERSION_CHECK=0
RUN mkdir -p /opt/probe/wheels /opt/probe-out && python3 /opt/probe/mkwheel.py /opt/probe/wheels localpkg \
 && head -c 1048576 /dev/urandom > /opt/probe/blob_1mb \
 && git init -q /opt/probe/localrepo && cd /opt/probe/localrepo && touch f && git add f \
 && git -c user.name=p -c user.email=p@example.org commit -q -m init
WORKDIR /app
