"""Run locally once with a dedicated Google desktop OAuth client."""
import argparse
import json
import os

import httpx
from google_auth_oauthlib.flow import InstalledAppFlow

from app.google import SCOPES, verify
from app.schedule import load_schedule


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("desktop_client")
    parser.add_argument("output")
    args = parser.parse_args()
    host = load_schedule().email
    flow = InstalledAppFlow.from_client_secrets_file(
        args.desktop_client, scopes=SCOPES, autogenerate_code_verifier=True)
    flow.run_local_server(host="127.0.0.1", port=0, open_browser=False,
                          prompt="consent", login_hint=host, timeout_seconds=300)
    credentials = flow.credentials
    if not credentials.refresh_token:
        raise SystemExit("No offline access granted")
    with httpx.Client() as client:
        verify(client, credentials.token, host)
    with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
        json.dump({key: getattr(credentials, key)
                   for key in ("client_id", "client_secret", "refresh_token")}, out)
    print("Verified primary calendar and Meet support for", host)


if __name__ == "__main__":
    main()
