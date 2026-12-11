"""ASGI-level limits and response headers, independent of the reverse proxy."""
from starlette.responses import JSONResponse

MAX_BODY = 65536


class HttpSecurityMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            await self.app(scope, receive, send)
            return

        async def secured_send(message):
            if message['type'] == 'http.response.start':
                headers = list(message.get('headers', []))
                values = {
                    b'cache-control': b'no-store',
                    b'x-content-type-options': b'nosniff',
                    b'x-frame-options': b'DENY',
                    b'referrer-policy': b'no-referrer',
                    b'content-security-policy': b"default-src 'none'; frame-ancestors 'none'; base-uri 'none'",
                }
                if scope.get('path', '').endswith(('/docs', '/redoc', '/docs/oauth2-redirect')):
                    values[b'content-security-policy'] = (
                        b"default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
                        b"style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; img-src 'self' data: https://fastapi.tiangolo.com; "
                        b"font-src 'self' data:; worker-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'"
                    )
                message = dict(message, headers=[(k, v) for k, v in headers if k.lower() not in values] + list(values.items()))
            await send(message)

        # Pre-read at most 64 KiB so a chunked request cannot partially reach an endpoint.
        # Disconnects are passed through without initiating a domain operation.
        data = bytearray()
        while True:
            msg = await receive()
            if msg['type'] == 'http.disconnect':
                return
            if msg['type'] != 'http.request':
                continue
            chunk = msg.get('body', b'')
            if len(data) + len(chunk) > MAX_BODY:
                await JSONResponse({'detail': 'Request body too large'}, status_code=413)(scope, receive, secured_send)
                return
            data.extend(chunk)
            if not msg.get('more_body', False):
                break
        delivered = False

        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {'type': 'http.request', 'body': bytes(data), 'more_body': False}
            return await receive()

        await self.app(scope, replay, secured_send)
