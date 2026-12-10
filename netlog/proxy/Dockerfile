# Recording proxy image of netlog. It also sets the nft rules that send the
# task's HTTP and HTTPS to the proxy (entrypoint mode `rules`).
# Build context: the netlog/ folder of this repository.

# A fixed version, since mitm_log.py compares an error text of this version.
FROM mitmproxy/mitmproxy:12.2.1
RUN apt-get update \
    && apt-get install -y --no-install-recommends nftables \
    && rm -rf /var/lib/apt/lists/*
COPY proxy/gen_ca.py proxy/mitm_log.py proxy/entrypoint.sh /opt/netlog-mitm/
ENTRYPOINT ["/opt/netlog-mitm/entrypoint.sh"]
CMD ["run"]
