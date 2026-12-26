//! Signing in at Turul's identity provider and at the providers that hold a person's
//! accounts, usually with a code that is typed on another page.

use std::sync::{Arc, Condvar, Mutex, PoisonError};
use std::time::{Duration, Instant};

use jiff::Timestamp;
use serde::Deserialize;
use url::Url;

use crate::error::{Error, Kind, Result};
use crate::http::{Answer, Seconds, SignInHttp, sign_in_url};
use crate::models::{AccountSignIn, SignIn};
use crate::page::page_sign_in;
use crate::text::{Secret, Text};
use crate::tokens::{Renewal, Session};

const DEVICE_CODE: &str = "urn:ietf:params:oauth:grant-type:device_code";
/// For providers that do not say how long a code lasts or how often to ask.
const LIFETIME: Duration = Duration::from_secs(900);
const INTERVAL: Duration = Duration::from_secs(5);
/// How long an identity provider may be unreachable before waiting ends.
const PATIENCE: Duration = Duration::from_secs(60);

/// Stops work on another thread, even while it waits.
#[derive(Clone, Debug, Default)]
pub struct Stop(Arc<(Mutex<bool>, Condvar)>);

impl Stop {
    pub fn stop(&self) {
        *self.0.0.lock().unwrap_or_else(PoisonError::into_inner) = true;
        self.0.1.notify_all();
    }

    pub fn is_stopped(&self) -> bool {
        *self.0.0.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// Waits, or fails as soon as someone stops the work.
    pub fn sleep(&self, time: Duration) -> Result<()> {
        let stopped = self.0.0.lock().unwrap_or_else(PoisonError::into_inner);
        let (stopped, _) = self
            .0
            .1
            .wait_timeout_while(stopped, time, |stopped| !*stopped)
            .unwrap_or_else(PoisonError::into_inner);
        if *stopped {
            Err(Error::stopped())
        } else {
            Ok(())
        }
    }
}

/// What a person has to do to sign in.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Prompt {
    /// The page to open.
    pub page: Text,
    /// The code to type there. Without one, the page only works on this computer.
    pub code: Option<Text>,
    /// The page with the code already filled in, when the provider offers one.
    pub direct_page: Option<Text>,
    pub lasts: Duration,
}

impl Prompt {
    /// The page that needs the least typing.
    pub fn address(&self) -> &Text {
        self.direct_page.as_ref().unwrap_or(&self.page)
    }
}

/// Opens a sign-in page. The address comes from a server, so anything but a web page,
/// which could start a program, is refused. Tells whether it worked.
pub fn open_in_browser(page: &Text) -> bool {
    web_page(page.raw()).is_some_and(|page| webbrowser::open(page.as_str()).is_ok())
}

fn web_page(page: &str) -> Option<Url> {
    let page = Url::parse(page).ok()?;
    matches!(page.scheme(), "https" | "http").then_some(page)
}

/// Tokens from one finished sign-in.
#[derive(Clone, Debug)]
pub struct Tokens {
    pub access_token: Secret,
    pub refresh_token: Option<Secret>,
    pub expires_at: Option<Timestamp>,
}

#[derive(Deserialize)]
struct Discovery {
    issuer: Text,
    token_endpoint: Text,
    #[serde(default)]
    device_authorization_endpoint: Option<Text>,
    #[serde(default)]
    revocation_endpoint: Option<Text>,
}

#[derive(Deserialize)]
struct DeviceAnswer {
    device_code: Secret,
    user_code: Text,
    #[serde(alias = "verification_url")]
    verification_uri: Text,
    #[serde(default)]
    verification_uri_complete: Option<Text>,
    #[serde(default)]
    expires_in: Option<Seconds>,
    #[serde(default)]
    interval: Option<Seconds>,
}

#[derive(Deserialize)]
pub(crate) struct TokenAnswer {
    #[serde(default)]
    access_token: Option<Secret>,
    #[serde(default)]
    refresh_token: Option<Secret>,
    #[serde(default)]
    expires_in: Option<Seconds>,
    #[serde(default)]
    pub error: Option<Text>,
    #[serde(default)]
    error_description: Option<Text>,
}

impl TokenAnswer {
    pub fn read(answer: &Answer) -> Result<Self> {
        parse(answer, "token")
    }

    pub fn tokens(self) -> Result<Tokens> {
        let token = self.access_token.filter(is_token);
        Ok(Tokens {
            access_token: token
                .ok_or_else(|| Error::protocol("the identity provider sent no usable token"))?,
            refresh_token: self.refresh_token,
            expires_at: self
                .expires_in
                .and_then(|seconds| Timestamp::now().checked_add(seconds.get()?).ok()),
        })
    }

    /// The provider's reason, without control characters or excess.
    pub fn reason(&self) -> String {
        let text = self.error_description.as_ref().or(self.error.as_ref());
        let text = text.map(Text::line).unwrap_or_default();
        text.chars().take(300).collect()
    }
}

/// Never quotes the answer, because it can contain tokens.
fn parse<T: serde::de::DeserializeOwned>(answer: &Answer, what: &str) -> Result<T> {
    let failed = |kind| {
        Error::new(
            kind,
            "sign_in_failed",
            format!(
                "the identity provider gave no usable {what} answer (HTTP status {})",
                answer.status
            ),
        )
    };
    if answer.status >= 500 || answer.status == 429 {
        return Err(failed(Kind::Unavailable));
    }
    serde_json::from_slice(&answer.body).map_err(|_| failed(Kind::Protocol))
}

/// Whether a token can be sent in a header.
pub(crate) fn is_token(token: &Secret) -> bool {
    let text = token.expose();
    !text.is_empty() && text.bytes().all(|byte| byte.is_ascii_graphic())
}

pub(crate) fn refused(message: impl AsRef<str>) -> Error {
    Error::new(Kind::Denied, "sign_in_refused", message)
}

/// Signs in where an account is, in the way that its provider offers.
pub(crate) fn account_sign_in(
    http: &SignInHttp,
    details: &AccountSignIn,
    show: &mut dyn FnMut(&Prompt),
    stop: &Stop,
) -> Result<Tokens> {
    match (&details.device_url, &details.page_url) {
        (Some(address), None) => device_sign_in(http, details, address, show, stop),
        (None, Some(page)) => page_sign_in(http, details, page, show, stop),
        _ => Err(Error::protocol(
            "the server does not say how to sign in to this account; ask its administrator",
        )),
    }
}

/// Runs a device sign-in until the person has agreed, refused or stopped it.
fn device_sign_in(
    http: &SignInHttp,
    details: &AccountSignIn,
    address: &Text,
    show: &mut dyn FnMut(&Prompt),
    stop: &Stop,
) -> Result<Tokens> {
    let device_url = sign_in_url("device sign-in", address)?;
    let token_url = sign_in_url("token", &details.token_url)?;
    let client_id = details.client_id.raw();
    let form = [("client_id", client_id), ("scope", details.scope.raw())];
    let answer = http.post(&device_url, &form)?;
    if answer.status != 200 {
        let answer: TokenAnswer = parse(&answer, "device sign-in")?;
        return Err(refused(format!(
            "the identity provider refused to start: {}",
            answer.reason()
        )));
    }
    let device: DeviceAnswer = parse(&answer, "device sign-in")?;
    sign_in_url("sign-in page", &device.verification_uri)?;
    let seconds = |given: &Option<Seconds>| given.as_ref().and_then(Seconds::get);
    let lasts = seconds(&device.expires_in).unwrap_or(LIFETIME);
    let direct_page = device
        .verification_uri_complete
        .filter(|page| sign_in_url("sign-in page", page).is_ok());
    show(&Prompt {
        page: device.verification_uri,
        code: Some(device.user_code),
        direct_page,
        lasts,
    });
    let mut form = vec![
        ("grant_type", DEVICE_CODE),
        ("device_code", device.device_code.expose()),
        ("client_id", client_id),
    ];
    if let Some(secret) = &details.client_secret {
        form.push(("client_secret", secret.expose()));
    }
    let mut interval = seconds(&device.interval).unwrap_or(INTERVAL);
    let end = Instant::now() + lasts.min(Duration::from_secs(3600));
    let mut heard = Instant::now();
    loop {
        stop.sleep(interval.max(Duration::from_millis(100)))?;
        if Instant::now() >= end {
            return Err(code_expired());
        }
        let answer = http.post(&token_url, &form);
        let answer = match answer.and_then(|answer| TokenAnswer::read(&answer)) {
            Err(error) if error.kind == Kind::Unavailable && heard.elapsed() < PATIENCE => continue,
            other => other?,
        };
        heard = Instant::now();
        match answer.error.as_deref() {
            None => return answer.tokens(),
            Some("authorization_pending") => {}
            Some("slow_down") => interval += Duration::from_secs(5),
            Some("access_denied" | "authorization_declined") => {
                return Err(refused("the sign-in was refused"));
            }
            Some("expired_token") => return Err(code_expired()),
            Some(_) => {
                return Err(refused(format!("the sign-in failed: {}", answer.reason())));
            }
        }
    }
}

fn code_expired() -> Error {
    Error::new(
        Kind::NotSignedIn,
        "code_expired",
        "the code expired before anyone used it",
    )
}

/// Signs in to Turul at the identity provider that the server names.
pub(crate) fn sign_in(
    http: &SignInHttp,
    about: &SignIn,
    show: &mut dyn FnMut(&Prompt),
    stop: &Stop,
) -> Result<Session> {
    let (Some(issuer), Some(client_id)) = (&about.issuer, &about.client_id) else {
        return Err(Error::protocol(
            "the server does not say where to sign in; ask its administrator",
        ));
    };
    let place = issuer.raw().trim_end_matches('/');
    let address = format!("{place}/.well-known/openid-configuration");
    let answer = http.get(&sign_in_url("issuer", &address.into())?)?;
    let found: Discovery = parse(&answer, "discovery")?;
    if found.issuer.raw().trim_end_matches('/') != place {
        return Err(Error::protocol(
            "the identity provider describes a different issuer than the server names",
        ));
    }
    let device_url = found.device_authorization_endpoint.ok_or_else(|| {
        Error::protocol("the identity provider does not offer signing in with a device code")
    })?;
    let details = AccountSignIn {
        device_url: Some(device_url),
        page_url: None,
        token_url: found.token_endpoint,
        client_id: client_id.clone(),
        client_secret: None,
        scope: about.scope.clone().unwrap_or_default(),
    };
    let tokens = account_sign_in(http, &details, show, stop)?;
    let revocation_url = found
        .revocation_endpoint
        .filter(|url| sign_in_url("revocation", url).is_ok());
    Ok(Session {
        access_token: tokens.access_token,
        expires_at: tokens.expires_at,
        renewal: tokens.refresh_token.map(|refresh_token| Renewal {
            refresh_token,
            token_url: details.token_url.raw().to_owned(),
            client_id: details.client_id.raw().to_owned(),
            scope: details.scope.raw().to_owned(),
            revocation_url: revocation_url.map(|url| url.raw().to_owned()),
        }),
    })
}

/// Trades a refresh token for new tokens. An error of kind `NotSignedIn` means that the
/// refresh token no longer works.
pub(crate) fn renew(http: &SignInHttp, renewal: &Renewal) -> Result<Session> {
    let url = sign_in_url("token", &renewal.token_url.as_str().into())?;
    let mut form = vec![
        ("grant_type", "refresh_token"),
        ("refresh_token", renewal.refresh_token.expose()),
        ("client_id", &renewal.client_id),
    ];
    if !renewal.scope.is_empty() {
        form.push(("scope", &renewal.scope));
    }
    let answer = TokenAnswer::read(&http.post(&url, &form)?)?;
    match answer.error.as_deref() {
        None => {}
        Some("invalid_grant" | "interaction_required" | "login_required") => {
            return Err(Error::not_signed_in("the sign-in has ended; sign in again"));
        }
        Some(_) => {
            return Err(Error::unavailable(format!(
                "the sign-in could not be renewed: {}",
                answer.reason()
            )));
        }
    }
    let tokens = answer.tokens()?;
    let refresh_token = tokens
        .refresh_token
        .unwrap_or_else(|| renewal.refresh_token.clone());
    Ok(Session {
        access_token: tokens.access_token,
        expires_at: tokens.expires_at,
        renewal: Some(Renewal {
            refresh_token,
            ..renewal.clone()
        }),
    })
}

/// Tells the identity provider to forget a refresh token. Failing is fine, because not
/// every provider offers this.
pub(crate) fn revoke(http: &SignInHttp, renewal: &Renewal) {
    let address = renewal.revocation_url.as_deref().map(Text::from);
    let url = address.and_then(|address| sign_in_url("revocation", &address).ok());
    if let Some(url) = url {
        let form = [
            ("token", renewal.refresh_token.expose()),
            ("token_type_hint", "refresh_token"),
            ("client_id", &renewal.client_id),
        ];
        let _ = http.post(&url, &form);
    }
}
