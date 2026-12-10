# Flow record of netlog. JSON logs, written as events happen, so that a trial
# that is torn down abruptly still leaves a usable record.
redef LogAscii::use_json = T;
# Packets that a container sends carry checksums that the network card would
# fill in (checksum offload). Zeek takes them as wrong and, without this, does
# not analyze them, so http.log and ssl.log stay empty.
redef ignore_checksums = T;

module Netlog;

export {
    redef enum Log::ID += { OPEN_LOG, PROGRESS_LOG };

    # One line when a connection is first seen. conn.log only gets its line
    # when the connection ends, which may be after the trial is collected.
    type OpenInfo: record {
        ts: time &log;
        uid: string &log;
        id: conn_id &log;
        proto: transport_proto &log;
    };

    # Byte counts of a connection that is still open, written every
    # progress_interval, so that a connection still open when the trial is
    # collected has its bytes on record.
    type ProgressInfo: record {
        ts: time &log;
        uid: string &log;
        orig_bytes: count &log;
        resp_bytes: count &log;
        state: string &log;
    };

    # How old the byte counts of a connection still open at collection can be.
    # Each open connection writes one line per interval.
    const progress_interval = 5sec;

    # The logs netrecord.py reads. Zeek's other default logs are turned off.
    const kept_logs: set[Log::ID] = {
        Conn::LOG, DNS::LOG, SSL::LOG, HTTP::LOG, OPEN_LOG, PROGRESS_LOG,
    };
}

event Netlog::progress(c: connection)
    {
    if ( ! connection_exists(c$id) )
        return;
    local cur = lookup_connection(c$id);
    if ( cur$uid != c$uid )
        return;
    Log::write(PROGRESS_LOG, [$ts=network_time(), $uid=cur$uid,
                              $orig_bytes=cur$orig$size, $resp_bytes=cur$resp$size,
                              $state=fmt("%s/%s", cur$orig$state, cur$resp$state)]);
    schedule progress_interval { Netlog::progress(cur) };
    }

event new_connection(c: connection)
    {
    # Docker's embedded resolver (127.0.0.11) is reached through a port rewrite,
    # so queries show up on a random high port. Learn it and parse it as DNS.
    if ( c$id$resp_h == 127.0.0.11 && c$id$resp_p != 53/udp && get_port_transport_proto(c$id$resp_p) == udp )
        Analyzer::register_for_port(Analyzer::ANALYZER_DNS, c$id$resp_p);
    Log::write(OPEN_LOG, [$ts=network_time(), $uid=c$uid, $id=c$id,
                          $proto=get_port_transport_proto(c$id$resp_p)]);
    schedule progress_interval { Netlog::progress(c) };
    }

event zeek_init() &priority=5
    {
    Log::create_stream(OPEN_LOG, [$columns=OpenInfo, $path="conn_open"]);
    Log::create_stream(PROGRESS_LOG, [$columns=ProgressInfo, $path="conn_progress"]);
    }

# After the scripts create their streams (priority 5) and before the packet
# filter framework writes the first line of packet_filter.log (priority -6).
event zeek_init() &priority=-5
    {
    local unused: set[Log::ID] = set();
    for ( id in Log::active_streams )
        if ( id !in kept_logs )
            add unused[id];
    for ( id in unused )
        Log::disable_stream(id);
    # Unbuffered, so that a line is on disk as soon as it is written.
    for ( id in kept_logs )
        Log::set_buf(id, F);
    }
