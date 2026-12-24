//! Blocking, authenticated Turul API client.

use std::{env, time::Duration};

use reqwest::{
    blocking::{Client, RequestBuilder},
    header::{AUTHORIZATION, HeaderValue},
    redirect::Policy,
};
use serde::{Deserialize, Serialize, de::DeserializeOwned};
use serde_json::{Map, Value};
use url::{Host, Url};

#[derive(Debug, thiserror::Error)]
pub enum Error {
    #[error("set TURUL_URL to an HTTPS server URL (HTTP is allowed only on loopback)")]
    InvalidUrl,
    #[error("missing or invalid token; run turul login or set TURUL_TOKEN")]
    InvalidToken,
    #[error("cannot access the OS keyring; check the credential store or set TURUL_TOKEN")]
    Keyring(#[source] keyring::Error),
    #[error("invalid review ID")]
    InvalidId,
    #[error("server returned HTTP {0}")]
    Http(reqwest::StatusCode),
    #[error("request failed: {0}")]
    Request(#[from] reqwest::Error),
}

#[derive(Debug, Serialize, Deserialize)]
pub struct User {
    pub sub: String,
    pub profile: String,
}

#[derive(Clone, Debug, Serialize)]
pub struct NewReview {
    pub profile: String,
    pub base: String,
    pub head: String,
}

impl Default for NewReview {
    fn default() -> Self {
        Self {
            profile: "default".into(),
            base: "HEAD~1".into(),
            head: "HEAD".into(),
        }
    }
}

#[derive(Debug, Serialize, Deserialize)]
pub struct Job {
    pub id: String,
    pub status: String,
}

#[derive(Debug, Serialize, Deserialize)]
pub struct Review {
    pub id: String,
    pub status: String,
    pub result: Option<Map<String, Value>>,
    pub error: Option<String>,
}

#[derive(Debug, Serialize, Deserialize)]
pub struct Graph {
    pub nodes: Vec<Value>,
    pub edges: Vec<Value>,
}

#[derive(Debug, Serialize, Deserialize)]
pub struct Profile {
    pub name: String,
    pub primary: String,
    pub kind: String,
    pub related: Vec<String>,
    pub context: Vec<String>,
    pub reviewers: Vec<String>,
    pub verifier: Option<String>,
}

#[derive(Debug, Serialize, Deserialize)]
pub struct Comparison {
    pub files: Vec<String>,
    pub selected: Option<usize>,
    pub rows: Vec<DiffRow>,
    pub omitted: Option<String>,
}

#[derive(Debug, Serialize, Deserialize)]
pub struct DiffRow {
    pub kind: String,
    pub base: Option<usize>,
    pub head: Option<usize>,
    pub left: String,
    pub right: String,
    pub findings: Vec<usize>,
}

/// A normalized API root. Credentials are scoped to the URL, including any path prefix.
#[derive(Clone, Debug)]
pub struct Server(Url);

impl Server {
    pub fn new(address: &str) -> Result<Self, Error> {
        let mut url = Url::parse(address).map_err(|_| Error::InvalidUrl)?;
        let loopback = match url.host() {
            Some(Host::Domain("localhost")) => true,
            Some(Host::Ipv4(ip)) => ip.is_loopback(),
            Some(Host::Ipv6(ip)) => ip.is_loopback(),
            _ => false,
        };
        if !(url.scheme() == "https" || (url.scheme() == "http" && loopback))
            || !url.username().is_empty()
            || url.password().is_some()
            || url.query().is_some()
            || url.fragment().is_some()
        {
            return Err(Error::InvalidUrl);
        }
        url.path_segments_mut()
            .map_err(|_| Error::InvalidUrl)?
            .pop_if_empty()
            .push("v1");
        Ok(Self(url))
    }

    pub fn from_env() -> Result<Self, Error> {
        Self::new(&env::var("TURUL_URL").map_err(|_| Error::InvalidUrl)?)
    }

    fn entry(&self) -> Result<keyring::Entry, Error> {
        keyring::Entry::new("turul", self.0.as_str()).map_err(Error::Keyring)
    }

    /// Validate a token before replacing the saved credential.
    pub fn login(&self, token: &str) -> Result<User, Error> {
        let user = self.with_token(token)?.me()?;
        self.entry()?.set_password(token).map_err(Error::Keyring)?;
        Ok(user)
    }

    pub fn connect(&self) -> Result<Api, Error> {
        let token = match env::var("TURUL_TOKEN") {
            Ok(token) => token,
            Err(env::VarError::NotPresent) => return self.saved(),
            Err(_) => return Err(Error::InvalidToken),
        };
        self.with_token(&token)
    }

    /// Never send the environment credential to a manually selected server.
    pub fn saved(&self) -> Result<Api, Error> {
        let token = self.entry()?.get_password().map_err(|e| match e {
            keyring::Error::NoEntry => Error::InvalidToken,
            _ => Error::Keyring(e),
        })?;
        self.with_token(&token)
    }

    pub fn with_token(&self, token: &str) -> Result<Api, Error> {
        if token.is_empty() || !token.bytes().all(|c| c.is_ascii_graphic()) {
            return Err(Error::InvalidToken);
        }
        let mut auth =
            HeaderValue::from_str(&format!("Bearer {token}")).map_err(|_| Error::InvalidToken)?;
        auth.set_sensitive(true);
        let http = Client::builder()
            .connect_timeout(Duration::from_secs(10))
            .timeout(Duration::from_secs(120))
            .no_proxy()
            .redirect(Policy::none())
            .build()?;
        Ok(Api {
            root: self.0.clone(),
            http,
            auth,
        })
    }
}

#[derive(Clone)]
pub struct Api {
    root: Url,
    http: Client,
    auth: HeaderValue,
}

impl Api {
    fn endpoint(&self, resource: &str, id: Option<&str>) -> Result<Url, Error> {
        let mut url = self.root.clone();
        {
            let mut path = url.path_segments_mut().map_err(|_| Error::InvalidUrl)?;
            path.push(resource);
            if let Some(id) = id {
                if matches!(id, "" | "." | "..") {
                    return Err(Error::InvalidId);
                }
                path.push(id);
            }
        }
        Ok(url)
    }

    fn send<T: DeserializeOwned>(&self, request: RequestBuilder) -> Result<T, Error> {
        let response = request
            .header(AUTHORIZATION, self.auth.clone())
            .send()
            .map_err(reqwest::Error::without_url)?;
        if !response.status().is_success() {
            return Err(Error::Http(response.status()));
        }
        Ok(response.json().map_err(reqwest::Error::without_url)?)
    }

    pub fn me(&self) -> Result<User, Error> {
        self.send(self.http.get(self.endpoint("me", None)?))
    }

    pub fn profiles(&self) -> Result<Vec<Profile>, Error> {
        self.send(self.http.get(self.endpoint("profiles", None)?))
    }

    pub fn diff(&self, id: &str, file: usize) -> Result<Comparison, Error> {
        self.send(
            self.http
                .get(self.endpoint("diff", Some(id))?)
                .query(&[("file", file)]),
        )
    }

    pub fn submit(&self, review: &NewReview) -> Result<Job, Error> {
        self.send(self.http.post(self.endpoint("reviews", None)?).json(review))
    }

    pub fn reviews(&self) -> Result<Vec<Value>, Error> {
        self.send(self.http.get(self.endpoint("reviews", None)?))
    }

    pub fn review(&self, id: &str) -> Result<Review, Error> {
        self.send(self.http.get(self.endpoint("reviews", Some(id))?))
    }

    pub fn usage(&self) -> Result<Vec<Value>, Error> {
        self.send(self.http.get(self.endpoint("usage", None)?))
    }

    pub fn usage_summary(&self) -> Result<Vec<Value>, Error> {
        self.send(
            self.http
                .get(self.endpoint("usage", None)?)
                .query(&[("summary", true)]),
        )
    }

    pub fn graph(&self, id: &str) -> Result<Graph, Error> {
        self.send(self.http.get(self.endpoint("graph", Some(id))?))
    }

    pub fn search(&self, id: &str, query: &str) -> Result<Vec<Value>, Error> {
        self.query("search", id, query)
    }

    pub fn impact(&self, id: &str, query: &str) -> Result<Vec<Value>, Error> {
        self.query("impact", id, query)
    }

    fn query(&self, resource: &str, id: &str, q: &str) -> Result<Vec<Value>, Error> {
        self.send(
            self.http
                .get(self.endpoint(resource, Some(id))?)
                .query(&[("q", q)]),
        )
    }
}
