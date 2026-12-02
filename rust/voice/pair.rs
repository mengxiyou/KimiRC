use super::{verify, Result, VoiceEvent, KEY_PAGE};
use crate::{store, text::tr};
use http_body_util::{BodyExt, Full};
use hyper::{
    body::{Body, Bytes},
    server::conn::http1,
    service::service_fn,
    Method, Request, Response, StatusCode,
};
use hyper_util::rt::TokioIo;
use rcgen::{CertificateParams, DistinguishedName, DnType, KeyPair};
use sha2::{Digest, Sha256};
use std::{
    cell::Cell,
    convert::Infallible,
    ffi::CStr,
    net::Ipv4Addr,
    ptr,
    rc::Rc,
    sync::{mpsc::SyncSender, Arc},
    time::Duration,
};
use tokio::{net::TcpListener, time::timeout};
use tokio_rustls::{
    rustls::{self, pki_types::PrivatePkcs8KeyDer},
    TlsAcceptor,
};

fn address() -> Result<Ipv4Addr> {
    let mut head = ptr::null_mut();
    if unsafe { libc::getifaddrs(&mut head) } != 0 {
        return Err("请连接 Wi-Fi，再按 Enter 重试");
    }
    let mut rows = Vec::new();
    let mut p = head;
    while !p.is_null() {
        let line = unsafe { &*p };
        if !line.ifa_addr.is_null()
            && unsafe { (*line.ifa_addr).sa_family } as i32 == libc::AF_INET
            && line.ifa_flags & (libc::IFF_UP as u32) != 0
        {
            let name = unsafe { CStr::from_ptr(line.ifa_name) }.to_string_lossy();
            let ip = unsafe { &*(line.ifa_addr as *const libc::sockaddr_in) }
                .sin_addr
                .s_addr
                .to_ne_bytes();
            if name.starts_with("wl") {
                rows.push((0, Ipv4Addr::from(ip)));
            } else if name.starts_with("eth") || name.starts_with("en") {
                rows.push((1, Ipv4Addr::from(ip)));
            }
        }
        p = line.ifa_next;
    }
    unsafe {
        libc::freeifaddrs(head);
    }
    rows.sort_by_key(|p| p.0);
    rows.into_iter()
        .map(|p| p.1)
        .find(|ip| !ip.is_loopback() && !ip.is_unspecified())
        .ok_or("请连接 Wi-Fi，再按 Enter 重试")
}
fn identity(ip: Ipv4Addr) -> Result<(TlsAcceptor, String)> {
    let error = "无法建立绑定连接";
    let mut params = CertificateParams::new(vec![ip.to_string()]).map_err(|_| error)?;
    let now = time::OffsetDateTime::now_utc();
    params.not_before = now - time::Duration::minutes(10);
    params.not_after = now + time::Duration::days(1);
    let mut name = DistinguishedName::new();
    name.push(DnType::CommonName, "KimiRC");
    params.distinguished_name = name;
    let key = KeyPair::generate().map_err(|_| error)?;
    let cert = params.self_signed(&key).map_err(|_| error)?;
    let hash: String = Sha256::digest(cert.der())
        .iter()
        .map(|b| format!("{b:02X}"))
        .collect();
    let cfg = rustls::ServerConfig::builder()
        .with_no_client_auth()
        .with_single_cert(
            vec![cert.der().clone()],
            PrivatePkcs8KeyDer::from(key.serialize_der()).into(),
        )
        .map_err(|_| error)?;
    Ok((TlsAcceptor::from(Arc::new(cfg)), hash))
}
fn response(code: StatusCode, body: String) -> Response<Full<Bytes>> {
    Response::builder().status(code).header("Content-Type","text/html; charset=utf-8").header("Cache-Control","no-store")
        .header("Referrer-Policy","no-referrer").header("X-Content-Type-Options","nosniff").header("X-Frame-Options","DENY")
        .header("Content-Security-Policy","default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
        .body(Full::new(Bytes::from(body))).expect("static response headers")
}
fn html(zh: bool, message: &str, verified: bool) -> String {
    let lang = if zh { "zh-CN" } else { "en" };
    let title = tr(zh, "绑定 DeepSeek");
    let form = if verified {
        String::new()
    } else {
        format!(
            r#"<form method="post" autocomplete="off"><label>DeepSeek API Key<input name="key" type="password" required maxlength="512" autocomplete="off" spellcheck="false"></label><button>{}</button></form><a href="{KEY_PAGE}" rel="noreferrer">{}</a>"#,
            tr(zh, "验证并绑定"),
            tr(zh, "去 DeepSeek 创建密钥")
        )
    };
    let feedback = tr(zh, message);
    format!(
        r#"<!doctype html><html lang="{lang}"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>KimiRC · {title}</title><style>body{{max-width:28rem;margin:12vh auto;padding:1.5rem;font:16px/1.5 system-ui}}input,button{{font:inherit;box-sizing:border-box;padding:.6em;width:100%;margin:.5em 0}}</style><main>KimiRC<h1>{title}</h1><p role="status">{feedback}</p>{form}</main></html>"#
    )
}
struct Form<'a> {
    host: String,
    origin: String,
    path: String,
    zh: bool,
    bound: Cell<bool>,
    events: &'a SyncSender<VoiceEvent>,
}
impl Form<'_> {
    async fn handle<B: Body<Data = Bytes> + Unpin>(
        &self,
        request: Request<B>,
    ) -> Response<Full<Bytes>> {
        let deny = |code| response(code, String::new());
        if request.uri().path_and_query().map(|u| u.as_str()) != Some(&self.path)
            || request.headers().get("host").and_then(|v| v.to_str().ok()) != Some(&self.host)
        {
            return deny(StatusCode::FORBIDDEN);
        }
        if self.bound.get() {
            return deny(StatusCode::GONE);
        }
        if request.method() == Method::GET {
            return response(StatusCode::OK, html(self.zh, "", false));
        }
        if request.method() != Method::POST {
            return deny(StatusCode::METHOD_NOT_ALLOWED);
        }
        let headers = request.headers();
        if headers
            .get("origin")
            .is_some_and(|h| h.as_bytes() != self.origin.as_bytes())
        {
            return deny(StatusCode::FORBIDDEN);
        }
        if headers
            .get("content-type")
            .and_then(|v| v.to_str().ok())
            .and_then(|s| s.split(';').next())
            != Some("application/x-www-form-urlencoded")
            || headers.contains_key("content-encoding")
        {
            return deny(StatusCode::UNSUPPORTED_MEDIA_TYPE);
        }
        let mut body = request.into_body();
        let mut bytes = Vec::new();
        while let Some(frame) = body.frame().await {
            let Ok(frame) = frame else {
                return deny(StatusCode::BAD_REQUEST);
            };
            if let Ok(data) = frame.into_data() {
                if bytes.len() + data.len() > 4096 {
                    return deny(StatusCode::PAYLOAD_TOO_LARGE);
                }
                bytes.extend_from_slice(&data);
            }
        }
        let mut fields = url::form_urlencoded::parse(&bytes);
        let Some((key_name, key)) = fields.next() else {
            return deny(StatusCode::BAD_REQUEST);
        };
        if key_name != "key" || fields.next().is_some() {
            return deny(StatusCode::BAD_REQUEST);
        }
        let _ = self.events.try_send(VoiceEvent::State("正在验证".into()));
        match verify(&key).await {
            Ok(()) => {
                self.bound.set(true);
                response(
                    StatusCode::OK,
                    html(self.zh, "已绑定，可以回到 Cardputer。", true),
                )
            }
            Err(e) => {
                let _ = self.events.try_send(VoiceEvent::State(e.into()));
                response(StatusCode::UNPROCESSABLE_ENTITY, html(self.zh, e, false))
            }
        }
    }
}
pub async fn listen(zh: bool, events: &SyncSender<VoiceEvent>) -> Result<()> {
    let addr = address()?;
    let (tls, fp) = identity(addr)?;
    let listener = TcpListener::bind((addr, 0))
        .await
        .map_err(|_| "无法建立绑定连接")?;
    let host = listener
        .local_addr()
        .map_err(|_| "无法建立绑定连接")?
        .to_string();
    let origin = format!("https://{host}");
    let path = format!(
        "/{}{}",
        store::nonce().map_err(|_| "无法建立绑定连接")?,
        store::nonce().map_err(|_| "无法建立绑定连接")?
    );
    let url = format!("{origin}{path}");
    let form = Rc::new(Form {
        host,
        origin,
        path,
        zh,
        bound: Cell::new(false),
        events,
    });
    let _ = events.try_send(VoiceEvent::Pair(url, fp[..16].to_owned()));
    timeout(Duration::from_secs(300), async {
        while !form.bound.get() {
            let (socket, _) = listener.accept().await.map_err(|_| "无法建立绑定连接")?;
            let Ok(Ok(stream)) = timeout(Duration::from_secs(5), tls.accept(socket)).await else {
                continue;
            };
            let form = form.clone();
            let handler = service_fn(move |request| {
                let form = form.clone();
                async move { Ok::<_, Infallible>(form.handle(request).await) }
            });
            let _ = timeout(
                Duration::from_secs(25),
                http1::Builder::new()
                    .max_buf_size(16384)
                    .keep_alive(false)
                    .serve_connection(TokioIo::new(stream), handler),
            )
            .await;
        }
        Ok(())
    })
    .await
    .map_err(|_| "二维码已过期，按 Enter 重新生成")?
}

#[cfg(test)]
mod tests {
    use super::*;
    #[tokio::test]
    async fn phone_form_checks_origin_single_use_and_does_not_echo_input() {
        let (events, _rx) = std::sync::mpsc::sync_channel(8);
        let f = Form {
            host: "127.0.0.1:1234".into(),
            origin: "https://127.0.0.1:1234".into(),
            path: "/synthetic".into(),
            zh: false,
            bound: Cell::new(false),
            events: &events,
        };
        let req = |method: Method, path: &str, origin: &str, body: &'static str| {
            Request::builder()
                .method(method)
                .uri(path)
                .header("Host", &f.host)
                .header("Origin", origin)
                .header("Content-Type", "application/x-www-form-urlencoded")
                .body(Full::new(Bytes::from_static(body.as_bytes())))
                .unwrap()
        };
        let page = f
            .handle(req(Method::GET, "/synthetic", &f.origin, ""))
            .await;
        assert_eq!(page.status(), 200);
        assert_eq!(page.headers()["cache-control"], "no-store");
        assert_eq!(
            f.handle(req(Method::GET, "/another", &f.origin, ""))
                .await
                .status(),
            403
        );
        assert_eq!(
            f.handle(req(
                Method::POST,
                "/synthetic",
                "https://example.invalid",
                "key=demo"
            ))
            .await
            .status(),
            403
        );
        assert_eq!(
            f.handle(req(Method::POST, "/synthetic", &f.origin, "key=a&key=b"))
                .await
                .status(),
            400
        );
        let invalid = f
            .handle(req(
                Method::POST,
                "/synthetic",
                &f.origin,
                "key=synthetic+invalid",
            ))
            .await;
        assert_eq!(invalid.status(), 422);
        let html = invalid.into_body().collect().await.unwrap().to_bytes();
        assert!(!std::str::from_utf8(&html)
            .unwrap()
            .contains("synthetic invalid"));
        f.bound.set(true);
        assert_eq!(
            f.handle(req(Method::GET, "/synthetic", &f.origin, ""))
                .await
                .status(),
            410
        );
        let (_, fp) = identity(Ipv4Addr::LOCALHOST).unwrap();
        assert_eq!(fp.len(), 64);
    }
}
