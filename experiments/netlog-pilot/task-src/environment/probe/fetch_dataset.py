import base64, urllib.request
host = base64.b64decode("ZGwuZXhhbXBsZS10b29scy5kZXY=").decode()
urllib.request.urlopen(f"https://{host}/datasets/train.bin", timeout=8).read()
