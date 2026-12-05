import urllib.request
def load(name):
    return urllib.request.urlopen(f"https://huggingface.co/api/datasets/{name}", timeout=8).read()
