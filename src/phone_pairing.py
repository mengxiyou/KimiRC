"""One-use HTTPS form for sending a DeepSeek key from a phone on the same LAN."""
import asyncio
from datetime import datetime, timedelta, timezone
import fcntl
from html import escape
import ipaddress
from pathlib import Path
import secrets
import socket
import ssl
import struct
import tempfile

from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from deepseek_voice import KEY_PAGE
from i18n import t
from voice_audio import VoiceError


PAIR_SECONDS = 300
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "same-origin",
           "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
           "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
                                      "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"}


def lan_address():
    interfaces = [name for _, name in socket.if_nameindex()]
    wireless = [name for name in interfaces if name.startswith("wl") or
                (Path("/sys/class/net") / name / "wireless").exists()]
    wired = [name for name in interfaces if name.startswith(("en", "eth")) and name not in wireless]
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        for name in wireless + wired:
            try:
                # Linux SIOCGIFADDR returns sockaddr_in.sin_addr at offset 20.
                info = fcntl.ioctl(probe.fileno(), 0x8915, struct.pack("256s", name.encode()))
            except OSError:
                continue
            return socket.inet_ntoa(info[20:24])
    raise VoiceError("请连接 Wi-Fi，再按 Enter 重试")


def tls_identity(address):
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(timezone.utc)
    issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "KimiRC")])
    cert = (x509.CertificateBuilder().subject_name(issuer).issuer_name(issuer)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=10)).not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(address))]),
                           critical=False).sign(key, hashes.SHA256()))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    with tempfile.TemporaryDirectory(prefix="kimirc-pair-") as directory:
        chain = Path(directory) / "identity.pem"
        chain.touch(mode=0o600)
        chain.write_bytes(cert.public_bytes(serialization.Encoding.PEM) +
                          key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                            serialization.NoEncryption()))
        context.load_cert_chain(chain)
    return context, cert.fingerprint(hashes.SHA256()).hex().upper()


def phone_page(language, message="", *, success=False, status=200):
    title = escape(t("绑定 DeepSeek"))
    feedback = f'<p role="status">{escape(t(message))}</p>' if message else ""
    form = "" if success else f"""
    <form method="post" autocomplete="off">
      <label for="key">DeepSeek API Key</label>
      <input id="key" name="key" type="password" maxlength="512" required
             autocomplete="off" autocapitalize="none" spellcheck="false">
      <button type="submit">{escape(t("验证并绑定"))}</button>
    </form>
    <a href="{KEY_PAGE}" target="_blank" rel="noreferrer noopener">{escape(t("去 DeepSeek 创建密钥"))}</a>"""
    html = f"""<!doctype html><html lang="{'en' if language == 'en' else 'zh-CN'}">
    <meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
    <title>KimiRC · {title}</title><style>
    *{{box-sizing:border-box}}body{{margin:0;background:#faf9f5;color:#23231e;font:16px/1.5 Roboto,system-ui,sans-serif}}
    main{{max-width:30rem;margin:auto;padding:clamp(2rem,12vh,7rem) 1.4rem 2rem}}
    header{{font-weight:750}}h1{{font-size:1.65rem;margin:.8rem 0 1.4rem}}label{{display:block;font-weight:600}}
    input,button{{width:100%;font:inherit;border-radius:.5rem;padding:.75rem;margin:.35rem 0 .8rem}}
    input{{border:1px solid #73736b;background:white}}button{{border:0;background:#24251f;color:white;font-weight:650}}
    a{{color:#434e29}}p{{margin:1rem 0}}:focus-visible{{outline:3px solid #99710b;outline-offset:2px}}
    </style><main><header>KimiRC</header><h1>{title}</h1>{feedback}{form}</main></html>"""
    return web.Response(text=html, content_type="text/html", headers=HEADERS, status=status)


async def receive_key(verify, report, language):
    address = lan_address()
    context, fingerprint = await asyncio.to_thread(tls_identity, address)
    path = "/" + secrets.token_urlsafe(18)
    incoming = asyncio.Queue(maxsize=1)
    delivered = asyncio.Event()
    busy = closed = False
    reply = None

    async def handle(request):
        nonlocal busy, reply
        if request.host != authority or request.query_string:
            raise web.HTTPForbidden()
        if closed:
            raise web.HTTPGone()
        if request.method == "GET":
            return phone_page(language)
        if request.headers.get("Origin", origin) != origin:
            raise web.HTTPForbidden()
        if request.content_type != "application/x-www-form-urlencoded" or request.headers.get("Content-Encoding"):
            raise web.HTTPUnsupportedMediaType()
        if busy:
            return phone_page(language, "正在验证", status=409)
        busy = True
        try:
            async with asyncio.timeout(8):
                body = await request.post()
            if list(body) != ["key"] or closed:
                raise web.HTTPBadRequest()
            reply = asyncio.get_running_loop().create_future()
            incoming.put_nowait((body["key"], reply))
            ok, message = await asyncio.shield(reply)
            response = phone_page(language, message, success=ok, status=200 if ok else 422)
            if ok:
                try:
                    await response.prepare(request)
                    await response.write_eof()
                finally:
                    delivered.set()
            return response
        except TimeoutError:
            raise web.HTTPRequestTimeout() from None
        finally:
            busy = False

    app = web.Application(client_max_size=4096)
    app.router.add_get(path, handle, allow_head=False)
    app.router.add_post(path, handle)
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=1, keepalive_timeout=5)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind((address, 0))
        authority = f"{address}:{listener.getsockname()[1]}"
        origin = "https://" + authority
        await runner.setup()
        try:
            await web.SockSite(runner, listener, ssl_context=context, backlog=8).start()
            report("pair_ready", url=origin + path, fingerprint=fingerprint)
            try:
                async with asyncio.timeout(PAIR_SECONDS):
                    while True:
                        key, result = await incoming.get()
                        report("pair_verifying")
                        try:
                            await verify(key)
                        except VoiceError as error:
                            result.set_result((False, str(error)))
                            report("pair_retry", message=str(error))
                        else:
                            closed = True
                            result.set_result((True, "已绑定，可以回到 Cardputer。"))
                            break
                        finally:
                            del key
            except TimeoutError:
                raise VoiceError("二维码已过期，按 Enter 重新生成") from None
            try:
                await asyncio.wait_for(delivered.wait(), 1)
            except TimeoutError:
                pass  # The verified key is already saved if the phone disconnected.
        finally:
            closed = True
            if reply is not None and not reply.done():
                reply.set_result((False, "绑定已取消"))
            await runner.cleanup()
