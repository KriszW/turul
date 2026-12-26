//! HTTP without surprises: no redirects, bounded answers and errors people can act on.

use std::io::ErrorKind;
use std::sync::Arc;
use std::time::Duration;

use serde::Deserialize;
use serde::de::DeserializeOwned;
use ureq::http;
use ureq::tls::{Certificate, RootCerts, TlsConfig, TlsProvider};
use ureq::{Agent, Proxy};
use url::Url;

use crate::error::{Error, Result};
use crate::models::ErrorResponse;
use crate::server::{Server, check_scheme};
use crate::text::{Secret, Text, clean_line};

const CONNECT: Duration = Duration::from_secs(10);
/// Answers can hold a lot of text, and the server may have to ask slow systems first.
const TURUL_TIME: Duration = Duration::from_secs(180);
const TURUL_SIZE: u64 = 64 * 1024 * 1024;
const SIGN_IN_TIME: Duration = Duration::from_secs(30);
const SIGN_IN_SIZE: u64 = 1024 * 1024;

#[cfg(windows)]
const TLS: TlsProvider = TlsProvider::NativeTls;
#[cfg(not(windows))]
const TLS: TlsProvider = TlsProvider::Rustls;

type Roots = Arc<Vec<Certificate<'static>>>;

pub(crate) struct Answer {
    pub status: u16,
    pub body: Vec<u8>,
}

/// Why there was no answer.
enum Trouble {
    /// The other side could not prove who it is. Nothing was sent.
    Untrusted,
    /// The connection broke, perhaps after the request arrived.
    Dropped,
    Other(Error),
}

impl Trouble {
    fn explain(self, host: &str) -> Error {
        match self {
            Self::Untrusted => Error::new(
                crate::Kind::Unavailable,
                "untrusted",
                format!(
                    "{host} has no certificate that is trusted here; if it uses a private \
                     certificate authority, name its file in TURUL_CA_FILE"
                ),
            ),
            Self::Dropped => {
                Error::unavailable(format!("the connection to {host} was interrupted"))
            }
            Self::Other(error) => error,
        }
    }
}

fn agent(roots: Option<&Roots>, direct: bool, time: Duration) -> Agent {
    let roots = match roots {
        Some(roots) => RootCerts::Specific(Arc::clone(roots)),
        None => RootCerts::PlatformVerifier,
    };
    let tls = TlsConfig::builder().provider(TLS).root_certs(roots).build();
    Agent::config_builder()
        .tls_config(tls)
        .http_status_as_error(false)
        .max_redirects(0)
        .max_redirects_will_error(false)
        .proxy(if direct { None } else { Proxy::try_from_env() })
        .timeout_connect(Some(CONNECT))
        .timeout_global(Some(time))
        .user_agent(concat!("turul-client/", env!("CARGO_PKG_VERSION")))
        .build()
        .new_agent()
}

fn send(
    agent: &Agent,
    request: http::request::Builder,
    body: Option<&[u8]>,
    host: &str,
    limit: u64,
) -> Result<Answer, Trouble> {
    let unusable = |_| Trouble::Other(Error::protocol("the request cannot be put into HTTP"));
    let answer = match body {
        Some(body) => agent.run(request.body(body).map_err(unusable)?),
        None => agent.run(request.body(()).map_err(unusable)?),
    };
    let mut answer = answer.map_err(|error| trouble(error, host, limit))?;
    let status = answer.status().as_u16();
    if answer.status().is_redirection() {
        return Err(Trouble::Other(Error::protocol(format!(
            "{host} answered with a redirect, which is never followed; check the address"
        ))));
    }
    let body = answer.body_mut().with_config().limit(limit).read_to_vec();
    Ok(Answer {
        status,
        body: body.map_err(|error| trouble(error, host, limit))?,
    })
}

fn trouble(error: ureq::Error, host: &str, limit: u64) -> Trouble {
    use ureq::Error as E;
    let unreachable = |why: &str| {
        Trouble::Other(Error::unavailable(format!(
            "{host} cannot be reached: {why}"
        )))
    };
    match error {
        E::HostNotFound => unreachable("the name is not known"),
        E::ConnectionFailed => unreachable("no connection was possible"),
        E::ConnectProxyFailed(_) | E::InvalidProxyUrl => unreachable("the proxy refused"),
        E::Timeout(_) => {
            Trouble::Other(Error::unavailable(format!("{host} did not answer in time")))
        }
        E::Io(error) => match error.kind() {
            ErrorKind::ConnectionRefused => unreachable("the connection was refused"),
            ErrorKind::InvalidData => Trouble::Untrusted,
            ErrorKind::TimedOut => unreachable("it did not answer in time"),
            _ => Trouble::Dropped,
        },
        E::Tls(_) | E::Pem(_) => Trouble::Untrusted,
        #[cfg(windows)]
        E::NativeTls(_) => Trouble::Untrusted,
        #[cfg(not(windows))]
        E::Rustls(_) => Trouble::Untrusted,
        E::BodyExceedsLimit(_) => Trouble::Other(Error::protocol(format!(
            "{host} answered with more than {} MB",
            limit / (1024 * 1024)
        ))),
        E::Protocol(_) | E::Http(_) | E::LargeResponseHeader(..) => {
            Trouble::Other(Error::protocol(format!("{host} did not answer in HTTP")))
        }
        _ => Trouble::Dropped,
    }
}

/// `scheme://host:port` without anything that might be secret.
fn host(url: &Url) -> String {
    clean_line(&url.origin().ascii_serialization())
}

// --- the Turul server ------------------------------------------------------------------

/// Sends requests to one Turul server and to nothing else.
pub(crate) struct TurulHttp {
    agent: Agent,
    origin: String,
}

pub(crate) struct Call<'a> {
    pub method: &'static str,
    /// The path and query, already encoded.
    pub target: &'a str,
    pub token: Option<&'a Secret>,
    pub body: Option<&'a [u8]>,
    pub submission_key: Option<&'a str>,
}

impl TurulHttp {
    pub fn new(server: &Server) -> Self {
        Self {
            agent: agent(server.roots.as_ref(), server.loopback, TURUL_TIME),
            origin: server.origin().to_owned(),
        }
    }

    pub fn send(&self, call: &Call<'_>) -> Result<Answer> {
        debug_assert!(call.target.starts_with('/'));
        let once = || {
            let mut request = http::Request::builder()
                .method(call.method)
                .uri(format!("{}{}", self.origin, call.target))
                .header("accept", "application/json");
            if let Some(token) = call.token {
                request = request.header("authorization", format!("Bearer {}", token.expose()));
            }
            if call.body.is_some() {
                request = request.header("content-type", "application/json");
            }
            if let Some(key) = call.submission_key {
                request = request.header("idempotency-key", key);
            }
            send(&self.agent, request, call.body, &self.origin, TURUL_SIZE)
        };
        // Repeating is safe unless it could start something twice.
        let repeatable = call.method != "POST" || call.submission_key.is_some();
        match once() {
            Err(Trouble::Dropped) if repeatable => once(),
            other => other,
        }
        .map_err(|trouble| trouble.explain(&self.origin))
    }
}

/// Reads an answer that succeeded, or the failure the server reported.
pub(crate) fn read<T: DeserializeOwned>(answer: &Answer, expected: u16) -> Result<T> {
    let body: &[u8] = match answer.status {
        status if status != expected => return Err(failure(answer)),
        204 => b"null",
        _ => &answer.body,
    };
    serde_json::from_slice(body).map_err(|error| {
        let why: String = error.to_string().chars().take(300).collect();
        Error::protocol(format!("the server's answer cannot be used: {why}"))
    })
}

fn failure(answer: &Answer) -> Error {
    match serde_json::from_slice::<ErrorResponse>(&answer.body) {
        Ok(ErrorResponse { error }) if answer.status >= 400 => {
            let message: String = error.message.chars().take(2000).collect();
            Error::from_server(answer.status, &error.code, &message)
        }
        _ => Error::from_server(
            answer.status,
            "unexpected",
            &format!("the server answered with HTTP status {}", answer.status),
        ),
    }
}

// --- sign-in servers -------------------------------------------------------------------

/// Talks to the identity provider and the providers' sign-in pages, never with a Turul
/// token.
pub(crate) struct SignInHttp {
    roots: Option<Roots>,
}

impl SignInHttp {
    pub fn new(server: &Server) -> Self {
        Self {
            roots: server.roots.clone(),
        }
    }

    pub fn get(&self, url: &Url) -> Result<Answer> {
        self.send(url, "GET", None)
    }

    pub fn post(&self, url: &Url, form: &[(&str, &str)]) -> Result<Answer> {
        let form = url::form_urlencoded::Serializer::new(String::new())
            .extend_pairs(form)
            .finish();
        self.send(url, "POST", Some(form.as_bytes()))
    }

    fn send(&self, url: &Url, method: &str, body: Option<&[u8]>) -> Result<Answer> {
        let host = host(url);
        let direct = check_scheme(url).unwrap_or(false);
        let trusting = |roots: Option<&Roots>| {
            let mut request = http::Request::builder()
                .method(method)
                .uri(url.as_str())
                .header("accept", "application/json");
            if body.is_some() {
                request = request.header("content-type", "application/x-www-form-urlencoded");
            }
            let agent = agent(roots, direct, SIGN_IN_TIME);
            send(&agent, request, body, &host, SIGN_IN_SIZE)
        };
        // These servers usually have public certificates, even when Turul has not.
        match (trusting(None), &self.roots) {
            (Err(Trouble::Untrusted), Some(roots)) => trusting(Some(roots)),
            (other, _) => other,
        }
        .map_err(|trouble| trouble.explain(&host))
    }
}

/// An address of a sign-in server: HTTPS, or anything on this computer.
pub(crate) fn sign_in_url(what: &str, address: &Text) -> Result<Url> {
    let wrong = |why: &str| {
        Error::protocol(format!(
            "the {what} address \"{}\" {why}",
            address.line().chars().take(200).collect::<String>()
        ))
    };
    let url = Url::parse(address.raw()).map_err(|_| wrong("is not a web address"))?;
    check_scheme(&url).map_err(wrong)?;
    if !url.username().is_empty() || url.password().is_some() {
        return Err(wrong("contains credentials"));
    }
    Ok(url)
}

/// Seconds, which some identity providers send as text.
#[derive(Deserialize)]
#[serde(untagged)]
pub(crate) enum Seconds {
    Number(f64),
    Text(String),
}

impl Seconds {
    pub fn get(&self) -> Option<Duration> {
        let seconds = match self {
            Self::Number(number) => *number,
            Self::Text(text) => text.parse().ok()?,
        };
        Duration::try_from_secs_f64(seconds).ok()
    }
}
