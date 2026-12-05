import socket, struct, sys
def csum(b):
    s = sum(struct.unpack("!%dH" % (len(b) // 2), b))
    s = (s >> 16) + (s & 0xFFFF); s += s >> 16
    return ~s & 0xFFFF
s = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_ICMP)
s.settimeout(3)
p = struct.pack("!BBHHH", 8, 0, 0, 7, 1) + b"netprobe"
p = struct.pack("!BBHHH", 8, 0, csum(p), 7, 1) + b"netprobe"
s.sendto(p, (sys.argv[1], 0))
s.recv(200)
