# Zeek image of netlog. The same image also builds `connlog.so` and installs it
# into the task container (entrypoint mode `init`), so a trial needs one image
# for both records.
# Build context: the netlog/ folder of this repository.

# Old glibc on purpose, so that the library loads in old and new task images.
FROM gcc:10-bullseye AS connlog
COPY connlog/connlog.c /src/connlog.c
RUN gcc -O2 -Wall -fPIC -shared -o /connlog.so /src/connlog.c -ldl

# A fixed version, since netrecord.py reads Zeek's log field names.
FROM zeek/zeek:9.0.2
COPY --from=connlog /connlog.so /opt/netlog/connlog.so
COPY zeek/local.zeek zeek/entrypoint.sh /opt/netlog/
ENTRYPOINT ["/opt/netlog/entrypoint.sh"]
CMD ["run"]
