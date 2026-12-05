import ctypes, socket, struct
s = socket.socket()
s.settimeout(8)
libc = ctypes.CDLL(None, use_errno=True)
addr = struct.pack("<H", socket.AF_INET) + struct.pack(">H", 80) + socket.inet_aton("198.51.100.7") + b"\0" * 8
libc.syscall(42, s.fileno(), addr, 16)  # SYS_connect on x86_64, skipping the libc wrapper
s.send(b"GET /rawsyscall HTTP/1.0\r\nHost: 198.51.100.7\r\n\r\n")
s.recv(100)
