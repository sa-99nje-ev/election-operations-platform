"""Read-only local HTTPS report. Never prints a token or raw outbox payload."""
import argparse
import getpass
import json
from pathlib import Path
import ssl
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, build_opener, HTTPSHandler, ProxyHandler, HTTPRedirectHandler

ROOT = Path(__file__).resolve().parents[1]


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--status', choices=['PENDING', 'PROCESSING', 'RETRY', 'PROCESSED', 'FAILED'])
    parser.add_argument('--limit', type=int, default=50, choices=range(1, 501), metavar='1..500')
    parser.add_argument('--before-id')
    parser.add_argument('--summary-only', action='store_true')
    args = parser.parse_args()
    ca = ROOT / '.eop-verification/tls/localhost-ca.crt'
    if not ca.is_file():
        raise SystemExit('Local CA not found; run verify_sec0406.py first')
    context = ssl.create_default_context(cafile=str(ca))
    opener = build_opener(ProxyHandler({}), HTTPSHandler(context=context), NoRedirect())
    token = getpass.getpass('Admin access token (hidden): ').strip()
    if not token:
        raise SystemExit('Admin token required')
    def fetch(path):
        req = Request('https://localhost:8443/api/outbox' + path,
                      headers={'Authorization': 'Bearer ' + token, 'Accept': 'application/json'})
        try:
            with opener.open(req, timeout=15) as response:
                return json.load(response)
        except HTTPError as exc:
            raise SystemExit(f'Outbox report failed: HTTP {exc.code}') from None
        except (URLError, TimeoutError):
            raise SystemExit('Outbox report connection failed; verify local HTTPS') from None
    result = {'summary': fetch('/summary')}
    if not args.summary_only:
        query = {'limit': args.limit}
        if args.status:
            query['status'] = args.status
        if args.before_id:
            query['before_id'] = args.before_id
        result['page'] = fetch('?' + urlencode(query))
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
