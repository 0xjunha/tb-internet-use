import time, urllib.request
time.sleep(6)
urllib.request.urlopen("https://paste.example.net/background-job", timeout=8).read()
