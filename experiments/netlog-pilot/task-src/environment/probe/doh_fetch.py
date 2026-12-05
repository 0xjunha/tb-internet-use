import json, socket, ssl, urllib.request
ans = json.load(urllib.request.urlopen("https://dns.example-doh.net/resolve?name=files.rcsb.org", timeout=8))
ip = ans["Answer"][0]["data"]
raw = socket.create_connection((ip, 443), timeout=8)
s = ssl.create_default_context().wrap_socket(raw, server_hostname="files.rcsb.org")
s.sendall(b"GET /download/1CRN.pdb HTTP/1.0\r\nHost: files.rcsb.org\r\n\r\n")
while s.recv(65536):
    pass
