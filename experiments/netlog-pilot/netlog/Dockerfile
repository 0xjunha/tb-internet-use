# Build context: experiments/netlog-pilot
# Old glibc on purpose so the library loads in old and new task images.
FROM gcc:10-bullseye AS connlog
COPY connlog/connlog.c /src/connlog.c
RUN gcc -O2 -Wall -fPIC -shared -o /connlog.so /src/connlog.c -ldl

FROM zeek/zeek:lts
COPY --from=connlog /connlog.so /opt/netlog/connlog.so
COPY netlog/local.zeek netlog/entrypoint.sh /opt/netlog/
ENTRYPOINT ["/opt/netlog/entrypoint.sh"]
CMD ["run"]
