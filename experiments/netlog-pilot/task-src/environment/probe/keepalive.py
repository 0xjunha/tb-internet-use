import http.client
c = http.client.HTTPSConnection("files.rcsb.org", timeout=8)
for i in range(3):
    c.request("GET", f"/k/{i}.pdb")
    c.getresponse().read()
