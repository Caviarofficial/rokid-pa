"""Check a private live PA upstream before exposing the HTTPS gateway."""
import argparse
import json
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


def check(upstream, token):
    parsed = urlsplit(upstream)
    if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "::1", "localhost"}:
        raise ValueError("PA upstream must use local loopback HTTP")

    def request(path, authorized=False, body=None):
        headers = {"Authorization": "Bearer " + token} if authorized else {}
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            with urlopen(Request(upstream.rstrip("/") + path, headers=headers, data=body), timeout=5) as reply:
                return reply.status, json.load(reply)
        except HTTPError as error:
            return error.code, {}

    status, health = request("/health")
    if status != 200 or health.get("profile") != "live" or health.get("query_mode") != "live":
        raise ValueError("PA must use the live profile and live queries")
    if request("/v1/state")[0] != 401:
        raise ValueError("Unauthenticated requests must be denied")
    if request("/v1/dev/drafts", authorized=True, body=b"{}")[0] not in {403, 404}:
        raise ValueError("Development endpoints must be disabled")
    if request("/v1/mobile/snapshot", authorized=True)[0] != 200:
        raise ValueError("The deployment smoke account cannot access the PA API")
    return health["query_configuration"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--upstream", default="http://127.0.0.1:8787")
    parser.add_argument("--token-file", type=argparse.FileType("r"), required=True)
    arguments = parser.parse_args()
    print(json.dumps(check(arguments.upstream, arguments.token_file.read().strip()), ensure_ascii=False))
