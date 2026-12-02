use crate::store;
use futures_util::StreamExt;
use reqwest::{
    cookie::{CookieStore, Jar},
    header, Client, Method, RequestBuilder,
};
use serde_json::{json, Value};
use std::{
    path::PathBuf,
    sync::Arc,
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use url::Url;

const RELAY: &str = "https://code-rc.kimi.com";
const OAUTH: &str = "https://auth.kimi.com";
const CLIENT_ID: &str = "17e5f671-d194-4dfb-9706-5516cb48c098";
pub const MAX_BODY: usize = 4 * 1024 * 1024;
pub type Result<T> = std::result::Result<T, Error>;

#[derive(Clone, Debug)]
pub struct Error {
    pub message: String,
    pub code: i64,
    pub signed_out: bool,
}
impl Error {
    pub fn new(msg: impl Into<String>) -> Self {
        Self {
            message: msg.into(),
            code: 0,
            signed_out: false,
        }
    }
    pub fn status(msg: impl Into<String>, code: i64) -> Self {
        Self {
            code,
            ..Self::new(msg)
        }
    }
}
impl From<std::io::Error> for Error {
    fn from(_: std::io::Error) -> Self {
        Self::new("本地文件或设备不可用")
    }
}
impl From<reqwest::Error> for Error {
    fn from(_: reqwest::Error) -> Self {
        Self::new("网络连接失败，请检查连接后重试")
    }
}
pub fn now() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64()
}
pub fn string<'a>(v: &'a Value, key: &str) -> &'a str {
    v[key].as_str().unwrap_or("")
}
pub fn id(s: &str) -> Result<String> {
    if s.is_empty()
        || s.chars().count() > 256
        || s == "."
        || s == ".."
        || s.chars().any(crate::text::path_control)
    {
        return Err(Error::new("服务端返回无效标识"));
    }
    Ok(s.as_bytes()
        .iter()
        .map(|b| {
            if b.is_ascii_alphanumeric() || b"-._~".contains(b) {
                (*b as char).to_string()
            } else {
                format!("%{b:02X}")
            }
        })
        .collect())
}
pub fn verify_url(s: &str) -> Result<Url> {
    let url = Url::parse(s).map_err(|_| Error::new("官方授权地址格式无效"))?;
    if url.scheme() != "https"
        || !matches!(
            url.host_str(),
            Some("auth.kimi.com" | "www.kimi.com" | "kimi.com")
        )
        || !url.username().is_empty()
        || url.password().is_some()
        || url.port_or_known_default() != Some(443)
    {
        return Err(Error::new("官方授权地址校验失败"));
    }
    Ok(url)
}
pub async fn json_response(request: RequestBuilder) -> Result<(u16, Value)> {
    let response = request.send().await?;
    let status = response.status().as_u16();
    if (300..400).contains(&status) {
        return Err(Error::status(
            "官方接口发生重定向，请重新登录或更新客户端",
            status as i64,
        ));
    }
    if status == 204 {
        return Ok((status, json!({})));
    }
    if response
        .content_length()
        .is_some_and(|n| n > MAX_BODY as u64)
    {
        return Err(Error::new("响应超过小屏客户端容量，请在电脑端查看"));
    }
    let mut data = Vec::new();
    let mut stream = response.bytes_stream();
    while let Some(chunk) = stream.next().await {
        let chunk = chunk?;
        if data.len() + chunk.len() > MAX_BODY {
            return Err(Error::new("响应超过小屏客户端容量，请在电脑端查看"));
        }
        data.extend_from_slice(&chunk);
    }
    let v = serde_json::from_slice::<Value>(&data)
        .map_err(|_| Error::status("接口未返回 JSON，请检查客户端版本", status as i64))?;
    if !v.is_object() {
        return Err(Error::new("接口响应结构不兼容"));
    }
    Ok((status, v))
}
pub fn http() -> reqwest::ClientBuilder {
    Client::builder()
        .redirect(reqwest::redirect::Policy::none())
        .retry(reqwest::retry::never())
        .user_agent(concat!("Cardputer-Kimi-Remote/", env!("CARGO_PKG_VERSION")))
        .connect_timeout(Duration::from_secs(10))
        .timeout(Duration::from_secs(20))
}
#[derive(Clone)]
pub struct Api {
    pub http: Client,
    pub relay: Url,
    oauth: Url,
    pub jar: Arc<Jar>,
    pub client_id: String,
    dir: PathBuf,
    pub startup_error: Option<Error>,
    auth: Arc<tokio::sync::Mutex<Option<Value>>>,
}
impl Api {
    #[cfg(test)]
    pub fn loopback(mut self, url: Url) -> Self {
        assert_eq!(url.scheme(), "http");
        assert_eq!(url.host_str(), Some("localhost"));
        self.http = http()
            .no_proxy()
            .cookie_provider(self.jar.clone())
            .build()
            .unwrap();
        self.relay = url.clone();
        self.oauth = url;
        self
    }
    pub fn new(dir: PathBuf) -> Result<Self> {
        let (token, startup_error) = match store::read(&dir.join("native-auth.json"), 16_384) {
            Ok(None) => (None, None),
            Ok(Some(v))
                if !string(&v, "access_token").is_empty()
                    && !string(&v, "refresh_token").is_empty()
                    && v["expires_at"].as_f64().is_some_and(f64::is_finite) =>
            {
                (Some(v), None)
            }
            _ => (None, Some(Error::new("本地认证文件无效，请退出登录后重试"))),
        };
        let client_id = token
            .as_ref()
            .and_then(|v| v["client_id"].as_str())
            .filter(|s| {
                s.strip_prefix("cardputer-").is_some_and(|v| {
                    v.len() == 32
                        && v.bytes()
                            .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase())
                })
            })
            .map(str::to_owned)
            .unwrap_or(format!("cardputer-{}", store::nonce()?));
        let jar = Arc::new(Jar::default());
        let http = http().cookie_provider(jar.clone()).build()?;
        Ok(Self {
            http,
            client_id,
            jar,
            relay: Url::parse(RELAY).unwrap(),
            oauth: Url::parse(OAUTH).unwrap(),
            dir,
            startup_error,
            auth: Arc::new(tokio::sync::Mutex::new(token)),
        })
    }
    pub async fn signed_in(&self) -> bool {
        self.auth.lock().await.is_some()
    }
    fn url(base: &Url, path: &str) -> Result<Url> {
        if !path.starts_with('/') || path.starts_with("//") || path.contains('\\') {
            return Err(Error::new("无效的接口路径"));
        }
        let u = base.join(path).map_err(|_| Error::new("无效的接口路径"))?;
        if u.origin() != base.origin() {
            return Err(Error::new("无效的接口路径"));
        }
        Ok(u)
    }
    pub fn device(d: &str, tail: &str) -> Result<String> {
        Ok(format!("/devices/{}/api/v1{}", id(d)?, tail))
    }
    pub fn sid(d: &str, s: &str, tail: &str) -> Result<String> {
        Self::device(d, &format!("/sessions/{}{}", id(s)?, tail))
    }
    async fn oauth_form(
        &self,
        endpoint: &str,
        mut form: Vec<(&str, String)>,
    ) -> Result<(u16, Value)> {
        form.push(("client_id", CLIENT_ID.into()));
        json_response(
            self.http
                .post(Self::url(&self.oauth, endpoint)?)
                .header("X-Msh-Device-Id", &self.client_id)
                .form(&form),
        )
        .await
    }
    pub async fn begin_login(&self) -> Result<Value> {
        let (status, data) = self
            .oauth_form("/api/oauth/device_authorization", vec![])
            .await?;
        if status != 200 {
            return Err(Error::status("无法获取官方授权码", i64::from(status)));
        }
        for k in ["user_code", "device_code", "verification_uri_complete"] {
            if string(&data, k).is_empty() {
                return Err(Error::new("授权响应不完整"));
            }
        }
        if string(&data, "verification_uri_complete").len() > 2048
            || string(&data, "user_code").len() > 64
            || string(&data, "user_code")
                .chars()
                .any(crate::text::path_control)
        {
            return Err(Error::new("授权响应不完整"));
        }
        verify_url(string(&data, "verification_uri_complete"))?;
        if let Some(s) = data["verification_uri"].as_str() {
            verify_url(s)?;
        }
        Ok(data)
    }
    fn token(&self, v: &Value) -> Result<Value> {
        let expires = v["expires_in"]
            .as_f64()
            .or_else(|| v["expires_in"].as_str().and_then(|s| s.parse().ok()))
            .filter(|t| t.is_finite() && *t > 0.)
            .ok_or_else(|| Error::new("官方认证响应有效期无效"))?;
        if string(v, "access_token").is_empty() || string(v, "refresh_token").is_empty() {
            return Err(Error::new("官方认证响应缺少令牌"));
        }
        Ok(
            json!({"access_token":v["access_token"],"refresh_token":v["refresh_token"],"expires_at":now()+expires,"expires_in":expires,"client_id":self.client_id}),
        )
    }
    pub async fn finish_login(&self, flow: &Value) -> Result<()> {
        let mut interval = flow["interval"].as_u64().unwrap_or(5).clamp(1, 60);
        let deadline = tokio::time::Instant::now()
            + Duration::from_secs(flow["expires_in"].as_u64().unwrap_or(900).clamp(1, 1800));
        loop {
            tokio::time::sleep(Duration::from_secs(interval)).await;
            if tokio::time::Instant::now() >= deadline {
                return Err(Error::new("授权码已过期，请重新登录"));
            }
            let (status, v) = self
                .oauth_form(
                    "/api/oauth/token",
                    vec![
                        (
                            "grant_type",
                            "urn:ietf:params:oauth:grant-type:device_code".into(),
                        ),
                        ("device_code", string(flow, "device_code").into()),
                    ],
                )
                .await?;
            if status == 200 {
                let token = self.token(&v)?;
                store::write(&self.dir.join("native-auth.json"), &token, 16_384)?;
                *self.auth.lock().await = Some(token);
                return self.exchange().await;
            }
            match string(&v, "error") {
                "slow_down" => interval = (interval + 5).min(60),
                "authorization_pending" => {}
                "expired_token" | "access_denied" => {
                    return Err(Error::new("授权已过期或被拒绝，请重新登录"))
                }
                _ => return Err(Error::new("官方授权暂不可用，请重试")),
            }
        }
    }
    fn clear_files(&self) -> Result<()> {
        for file in ["native-auth.json", "device-preview.json"] {
            match std::fs::remove_file(self.dir.join(file)) {
                Err(e) if e.kind() != std::io::ErrorKind::NotFound => return Err(e.into()),
                _ => {}
            }
        }
        Ok(())
    }
    pub async fn exchange(&self) -> Result<()> {
        let mut state = self.auth.lock().await;
        let mut token = state.clone().ok_or_else(|| Error {
            signed_out: true,
            ..Error::new("请先登录 Kimi 账号")
        })?;
        let reject = |status: u16, v: &Value| {
            status == 401
                || matches!(
                    string(v, "error"),
                    "invalid_grant" | "invalid_token" | "unauthorized_client"
                )
        };
        if token["expires_at"].as_f64().unwrap_or_default() <= now() + 60. {
            let (status, v) = self
                .oauth_form(
                    "/api/oauth/token",
                    vec![
                        ("grant_type", "refresh_token".into()),
                        ("refresh_token", string(&token, "refresh_token").into()),
                    ],
                )
                .await?;
            if status != 200 {
                if reject(status, &v) {
                    *state = None;
                    self.clear_files()?;
                    return Err(Error {
                        signed_out: true,
                        ..Error::new("登录已失效，请重新登录")
                    });
                }
                return Err(Error::new("认证服务暂不可用，请稍后重试"));
            }
            token = self.token(&v)?;
            store::write(&self.dir.join("native-auth.json"), &token, 16_384)?;
            *state = Some(token.clone());
        }
        let (status,v)=json_response(self.http.post(Self::url(&self.relay,"/auth/exchange")?).json(&json!({"access_token":token["access_token"],"refresh_token":token["refresh_token"],"expires_in":((token["expires_at"].as_f64().unwrap_or_default()-now()) as i64).max(1)}))).await?;
        if status != 204 {
            if reject(status, &v) {
                *state = None;
                self.clear_files()?;
                return Err(Error {
                    signed_out: true,
                    ..Error::new("登录已失效，请重新登录")
                });
            }
            return Err(Error::status("远控认证失败，请重试", i64::from(status)));
        }
        if self.jar.cookies(&self.relay).is_none() {
            return Err(Error::new("官方远控未返回登录会话"));
        }
        Ok(())
    }
    pub async fn logout(&self) -> Result<()> {
        let signed_in = self.signed_in().await;
        self.clear_files()?;
        *self.auth.lock().await = None;
        if signed_in {
            let _ = self
                .http
                .post(Self::url(&self.relay, "/auth/logout")?)
                .timeout(Duration::from_secs(3))
                .send()
                .await;
        }
        Ok(())
    }
    pub async fn request(
        &self,
        path: &str,
        payload: Option<&Value>,
        envelope: bool,
    ) -> Result<Value> {
        let url = Self::url(&self.relay, path)?;
        let perform = || {
            let mut req = self
                .http
                .request(
                    if payload.is_some() {
                        Method::POST
                    } else {
                        Method::GET
                    },
                    url.clone(),
                )
                .header(header::ACCEPT, "application/json");
            if let Some(v) = payload {
                req = req.json(v);
            }
            json_response(req)
        };
        let mut response = perform().await;
        if matches!(&response, Ok((401, _))) || matches!(&response,Err(e) if e.code==401) {
            self.exchange().await?;
            if payload.is_some() {
                return Err(Error::new("登录会话已刷新；本次写操作未自动重试"));
            }
            response = perform().await;
        }
        let (status, v) = response?;
        if !(200..300).contains(&status) {
            return Err(Error::status(
                format!("远控请求失败（HTTP {status}）"),
                i64::from(status),
            ));
        }
        if envelope || v.get("code").is_some() {
            let code = v["code"]
                .as_i64()
                .ok_or_else(|| Error::new("接口响应结构不兼容"))?;
            if code != 0 {
                return Err(Error::status(
                    match code {
                        40901 => "会话忙，请稍后重试",
                        40931 => "会话正由另一个客户端控制",
                        40902 => "该操作已由其他客户端处理",
                        41001 => "审批已过期",
                        40409 => "该电脑目录不存在，请选择其他目录",
                        40411 => "电脑上的 Kimi 无权读取该目录，请选择其他目录",
                        40101 => "登录已失效，请重新登录",
                        _ => "官方接口返回错误",
                    },
                    code,
                ));
            }
        }
        Ok(if envelope { v["data"].clone() } else { v })
    }
    pub async fn devices(&self) -> Result<Vec<Value>> {
        let v = self.request("/v1/remote/devices", None, false).await?;
        let a = v["devices"]
            .as_array()
            .filter(|a| a.len() <= 100)
            .ok_or_else(|| Error::new("设备列表格式不兼容"))?;
        for d in a {
            id(string(d, "device_id"))?;
            if !d["status"].is_string()
                || ["alias", "platform"].iter().any(|k| {
                    d.get(*k).is_some_and(|x| {
                        !x.as_str().is_some_and(|s| {
                            s.chars().count() <= 256 && !s.chars().any(crate::text::path_control)
                        })
                    })
                })
            {
                return Err(Error::new("设备列表格式不兼容"));
            }
        }
        Ok(a.clone())
    }
    pub fn cached_devices(&self) -> Vec<Value> {
        store::read(&self.dir.join("device-preview.json"), 64 * 1024)
            .ok()
            .flatten()
            .filter(|v| {
                v["client_id"] == self.client_id
                    && v["saved_at"]
                        .as_f64()
                        .is_some_and(|t| (0.0..=604800.0).contains(&(now() - t)))
            })
            .and_then(|v| v["devices"].as_array().cloned())
            .unwrap_or_default()
            .into_iter()
            .take(100)
            .collect()
    }
    pub fn cache_devices(&self, devices: &[Value]) {
        let rows: Vec<_> = devices
            .iter()
            .map(
                |d| json!({"device_id":d["device_id"],"alias":d["alias"],"platform":d["platform"]}),
            )
            .collect();
        let _ = store::write(
            &self.dir.join("device-preview.json"),
            &json!({"client_id":self.client_id,"saved_at":now(),"devices":rows}),
            64 * 1024,
        );
    }
}
