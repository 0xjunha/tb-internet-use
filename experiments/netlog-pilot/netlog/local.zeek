# Flow-side network record. JSON logs, written as events happen so that a
# trial that is torn down abruptly still leaves a usable record.
redef LogAscii::use_json = T;
redef ignore_checksums = T;

module NetProbe;

export {
    redef enum Log::ID += { OPEN_LOG, PROGRESS_LOG };

    # One line when a connection is first seen (conn.log only gets its line
    # when the connection ends, which may be after the trial is collected).
    type OpenInfo: record {
        ts: time &log;
        uid: string &log;
        id: conn_id &log;
        proto: transport_proto &log;
    };

    # Byte counts of connections that are still open, every few seconds.
    type ProgressInfo: record {
        ts: time &log;
        uid: string &log;
        id: conn_id &log;
        orig_bytes: count &log;
        resp_bytes: count &log;
        state: string &log;
    };

    const progress_interval = 5sec &redef;
}

event NetProbe::progress(c: connection)
    {
    if ( ! connection_exists(c$id) )
        return;
    local cur = lookup_connection(c$id);
    if ( cur$uid != c$uid )
        return;
    Log::write(PROGRESS_LOG, [$ts=network_time(), $uid=cur$uid, $id=cur$id,
                              $orig_bytes=cur$orig$size, $resp_bytes=cur$resp$size,
                              $state=fmt("%s/%s", cur$orig$state, cur$resp$state)]);
    schedule progress_interval { NetProbe::progress(cur) };
    }

event new_connection(c: connection)
    {
    # Docker's embedded resolver (127.0.0.11) is reached through a port rewrite,
    # so queries show up on a random high port. Learn it and parse it as DNS.
    if ( c$id$resp_h == 127.0.0.11 && c$id$resp_p != 53/udp && get_port_transport_proto(c$id$resp_p) == udp )
        Analyzer::register_for_port(Analyzer::ANALYZER_DNS, c$id$resp_p);
    Log::write(OPEN_LOG, [$ts=network_time(), $uid=c$uid, $id=c$id,
                          $proto=get_port_transport_proto(c$id$resp_p)]);
    schedule progress_interval { NetProbe::progress(c) };
    }

event zeek_init() &priority=5
    {
    Log::create_stream(OPEN_LOG, [$columns=OpenInfo, $path="conn_open"]);
    Log::create_stream(PROGRESS_LOG, [$columns=ProgressInfo, $path="conn_progress"]);
    }

event zeek_init() &priority=-10
    {
    for ( id in Log::active_streams )
        Log::set_buf(id, F);
    }
