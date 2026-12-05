import json, urllib.request
meta = json.load(urllib.request.urlopen("https://docs.example.org/api/latest.json", timeout=8))
urllib.request.urlopen(meta["url"], timeout=8).read()
