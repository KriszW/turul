//! A pretend Turul with a sign-in page, for journeys that need no lab.
//!
//! It keeps just enough state to be signed in to, linked, and asked questions. Its text is
//! hostile on purpose: whatever shows it must stay harmless.

use std::collections::{BTreeMap, BTreeSet};
use std::sync::{Arc, LazyLock, Mutex, MutexGuard, PoisonError};

use base64::Engine;
use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};

use crate::questions;
use crate::stub::{Answer, Request, Stub};

/// Clears a screen, changes a window title and reverses text when printed as it is.
pub const HOSTILE: &str = "\u{1b}[2J\u{1b}]0;owned\u{7}\u{202e}evil\u{9b}31m";

/// What the program of `by_page` has to know.
pub const CLIENT_SECRET: &str = "client-secret-1";

/// What the person does on the sign-in page.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Consent {
    /// Agrees before the second question for a token.
    Agree,
    Refuse,
    /// Never comes to the page.
    Wait,
}

/// How a question ends.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Outcome {
    Answered,
    /// With an answer that says only what is not known.
    Unknown,
    Failure,
    /// Runs until it is cancelled.
    Endless,
}

pub struct World {
    pub consent: Consent,
    pub outcome: Outcome,
    /// Seconds that new access tokens last.
    pub lifetime: u64,
    /// Offers people a token instead of a sign-in page.
    pub by_token: bool,
    pub accounts: Vec<Value>,
    pub profiles: Vec<Value>,
    /// Newest first.
    pub questions: Vec<Value>,
    /// The coding agents that the server remembers.
    pub agents: BTreeSet<String>,
    /// Answers that replace the usual ones, by method and path.
    pub instead: Vec<(String, Answer)>,
    access: BTreeSet<String>,
    /// Refresh tokens that still work, with the access token that ends with them.
    refresh: BTreeMap<String, String>,
    asked: u32,
    issued: u32,
    /// The code that the page gave, with what has to prove the right to it.
    given: Option<(String, Value)>,
}

impl World {
    /// Answers `call`, such as `GET /v1/me`, with something else from now on.
    pub fn answer(&mut self, call: &str, answer: Answer) {
        self.instead.retain(|(known, _)| known != call);
        self.instead.push((call.to_owned(), answer));
    }

    /// Ends every access token, and also every refresh token when `entirely`.
    pub fn end_sign_ins(&mut self, entirely: bool) {
        self.access.clear();
        if entirely {
            self.refresh.clear();
        }
    }

    /// An access token that works, as if somebody had signed in.
    pub fn issue(&mut self) -> String {
        self.issued += 1;
        let token = format!("access-secret-{}", self.issued);
        self.allow(&token);
        token
    }

    /// Accepts an access token, whoever it came from.
    pub fn allow(&mut self, token: &str) {
        self.access.insert(token.to_owned());
    }

    fn tokens(&mut self) -> Answer {
        let access = self.issue();
        let refresh = format!("refresh-secret-{}", self.issued);
        self.refresh.insert(refresh.clone(), access.clone());
        Answer::json(
            200,
            &json!({
                "access_token": access, "refresh_token": refresh, "token_type": "Bearer",
                "expires_in": self.lifetime,
            }),
        )
    }
}

pub struct Turul {
    pub stub: Stub,
    world: Arc<Mutex<World>>,
}

impl Default for Turul {
    fn default() -> Self {
        Self::start()
    }
}

impl Turul {
    pub fn start() -> Self {
        let world = Arc::new(Mutex::new(world()));
        let served = Arc::clone(&world);
        let stub = Stub::http(move |request| {
            let mut world = served.lock().unwrap_or_else(PoisonError::into_inner);
            answer(&mut world, request)
        });
        Self { stub, world }
    }

    pub fn url(&self) -> &str {
        self.stub.url()
    }

    pub fn world(&self) -> MutexGuard<'_, World> {
        self.world.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

// --- answering -------------------------------------------------------------------------

fn answer(world: &mut World, request: &Request) -> Answer {
    let call = format!("{} {}", request.method, request.path);
    if let Some((_, answer)) = world.instead.iter().find(|(known, _)| *known == call) {
        return answer.clone();
    }
    let host = request.header("host").unwrap_or("127.0.0.1");
    let page = format!("http://{host}/login");

    match call.as_str() {
        "GET /health" => return Answer::json(200, &json!({"status": "ok"})),
        "GET /ready" => {
            return Answer::json(200, &json!({"status": "ok", "checks": {"database": true}}));
        }
        "GET /v1/auth" if world.by_token => {
            return Answer::json(200, &json!({"method": "token"}));
        }
        "GET /v1/auth" => {
            return Answer::json(
                200,
                &json!({"method": "oidc", "issuer": page, "client_id": "turul-test",
                    "scope": "openid offline_access"}),
            );
        }
        "GET /login/.well-known/openid-configuration" => {
            return Answer::json(
                200,
                &json!({"issuer": page, "token_endpoint": format!("{page}/token"),
                    "device_authorization_endpoint": format!("{page}/device"),
                    "revocation_endpoint": format!("{page}/revoke")}),
            );
        }
        "POST /login/device" | "POST /provider/device" => {
            world.asked = 0;
            return Answer::json(
                200,
                &json!({"device_code": "device-secret", "user_code": "WDJB-MJHT",
                    "verification_uri": format!("{page}/approve"),
                    "verification_uri_complete": format!("{page}/approve?user_code=WDJB-MJHT"),
                    "expires_in": 300, "interval": 0.1}),
            );
        }
        "GET /provider/page" => return provider_page(world, request),
        "POST /login/token" | "POST /provider/token" => return token(world, request),
        "POST /login/revoke" => {
            world
                .refresh
                .remove(&request.field("token").unwrap_or_default());
            return Answer::text(200, "");
        }
        _ => {}
    }
    if !request
        .bearer()
        .is_some_and(|token| world.access.contains(token))
    {
        return Answer::error(401, "unauthenticated", "the token is not valid");
    }
    if let Some(refused) = beyond_the_contract(request) {
        return refused;
    }
    api(world, request)
}

/// Refuses numbers and names in a query that the real server would refuse too.
fn beyond_the_contract(request: &Request) -> Option<Answer> {
    static CONTRACT: LazyLock<Value> = LazyLock::new(|| {
        serde_json::from_str(include_str!("../../openapi.json")).expect("the contract is JSON")
    });
    let is_asked = |path: &str| {
        let (path, asked) = (path.split('/'), request.path.split('/'));
        path.clone().count() == asked.clone().count()
            && path
                .zip(asked)
                .all(|(part, asked)| part.starts_with('{') || part == asked)
    };
    let mut paths = CONTRACT["paths"].as_object()?.iter();
    let (_, methods) = paths.find(|(path, _)| is_asked(path))?;
    let parameters = methods[request.method.to_lowercase()]["parameters"].as_array();
    let known: Vec<_> = parameters.into_iter().flatten().collect();
    for pair in request.query.split('&').filter(|pair| !pair.is_empty()) {
        let name = pair.split('=').next().unwrap_or_default();
        let Some(parameter) = known.iter().find(|known| known["name"] == name) else {
            return Some(Answer::error(422, "invalid", &format!("{name}: unknown")));
        };
        let schema = &parameter["schema"];
        if schema["type"] == "integer" {
            let value = request.field(name)?.parse::<u64>().unwrap_or(u64::MAX);
            let allowed = schema["minimum"].as_u64()?..=schema["maximum"].as_u64()?;
            if !allowed.contains(&value) {
                return Some(Answer::error(
                    422,
                    "invalid",
                    &format!("{name}: {allowed:?}"),
                ));
            }
        }
    }
    None
}

/// The page of a provider that offers no codes, where the person has already chosen.
fn provider_page(world: &mut World, request: &Request) -> Answer {
    let field = |name: &str| request.field(name).unwrap_or_default();
    let redirect = field("redirect_uri");
    let is_right = redirect.starts_with("http://127.0.0.1:")
        && (field("response_type"), field("client_id")) == ("code".into(), "client".into())
        && (field("code_challenge_method"), field("prompt")) == ("S256".into(), "consent".into());
    if !is_right {
        return Answer::text(400, "this is not how to ask");
    }
    let answer = match world.consent {
        Consent::Wait => return Answer::text(200, "Do you agree?"),
        Consent::Refuse => "error=access_denied".to_owned(),
        Consent::Agree => {
            world.issued += 1;
            let code = format!("code-secret-{}", world.issued);
            let proof = json!([redirect, field("code_challenge")]);
            world.given = Some((code.clone(), proof));
            format!("code={code}")
        }
    };
    let back = format!("{redirect}/?state={}&{answer}", field("state"));
    Answer::text(302, "").with("location", &back)
}

/// Trades the code of the page for tokens, once.
fn trade(world: &mut World, request: &Request) -> Answer {
    let field = |name: &str| request.field(name).unwrap_or_default();
    if (field("client_id"), field("client_secret")) != ("client".into(), CLIENT_SECRET.into()) {
        return Answer::json(401, &json!({"error": "invalid_client"}));
    }
    let challenge = URL_SAFE_NO_PAD.encode(Sha256::digest(field("code_verifier")));
    let proof = json!([field("redirect_uri"), challenge]);
    match world.given.take() {
        Some(given) if given == (field("code"), proof) => world.tokens(),
        _ => Answer::json(400, &json!({"error": "invalid_grant"})),
    }
}

fn token(world: &mut World, request: &Request) -> Answer {
    if request.field("grant_type").as_deref() == Some("authorization_code") {
        return trade(world, request);
    }
    if request.field("grant_type").as_deref() == Some("refresh_token") {
        let known = world
            .refresh
            .remove(&request.field("refresh_token").unwrap_or_default());
        return match known {
            Some(access) => {
                world.access.remove(&access);
                world.tokens()
            }
            None => Answer::json(400, &json!({"error": "invalid_grant"})),
        };
    }
    world.asked += 1;
    match world.consent {
        Consent::Agree if world.asked > 1 => world.tokens(),
        Consent::Refuse => Answer::json(400, &json!({"error": "access_denied"})),
        _ => Answer::json(400, &json!({"error": "authorization_pending"})),
    }
}

fn api(world: &mut World, request: &Request) -> Answer {
    let parts: Vec<_> = request.path.trim_matches('/').split('/').collect();
    let nothing = || Answer::text(204, "");
    match (request.method.as_str(), parts.as_slice()) {
        ("GET", ["v1", "me"]) => Answer::json(
            200,
            &json!({"subject": "alice", "method": "oidc", "workspace": "shop",
                "workspace_revision": "r1", "profiles": ["backend", "rules-only"]}),
        ),
        ("GET", ["v1", "profiles"]) => {
            let missing: Vec<_> = world
                .accounts
                .iter()
                .filter(|account| account["linked"] == false && account["name"] == "code")
                .map(|account| account["name"].clone())
                .collect();
            let mut profiles = world.profiles.clone();
            for profile in &mut profiles {
                profile["missing_accounts"] = json!(missing);
            }
            Answer::json(200, &json!(profiles))
        }
        ("GET", ["v1", "accounts"]) => {
            let mut accounts = world.accounts.clone();
            for account in &mut accounts {
                if account["sign_in"].is_object() {
                    let host = request.header("host").unwrap_or_default();
                    let page = format!("http://{host}/provider");
                    if account["sign_in"]["page_url"].is_null() {
                        account["sign_in"]["device_url"] = json!(format!("{page}/device"));
                    } else {
                        let page = format!("{page}/page?prompt=consent");
                        account["sign_in"]["page_url"] = json!(page);
                    }
                    account["sign_in"]["token_url"] = json!(format!("{page}/token"));
                }
            }
            Answer::json(200, &json!(accounts))
        }
        (method, ["v1", "accounts", name, rest @ ..]) => {
            let account = world.accounts.iter_mut().find(|a| a["name"] == **name);
            match (method, rest, account) {
                (_, _, None) => Answer::error(404, "not_found", "there is no such account"),
                ("PUT", [], Some(account)) => {
                    account["linked"] = json!(true);
                    nothing()
                }
                ("DELETE", [], Some(account)) => {
                    account["linked"] = json!(false);
                    nothing()
                }
                ("POST", ["check"], Some(account)) if account["linked"] == true => nothing(),
                _ => Answer::error(403, "account_not_linked", "the account is not linked"),
            }
        }
        ("GET", ["v1", "usage"]) => Answer::json(200, &usage()),
        _ => questions::api(world, request, &parts),
    }
}

// --- what is in it ---------------------------------------------------------------------

/// An account that is linked on a page, without a code. The pretend server has none until
/// a test adds it.
pub fn by_page() -> Value {
    json!({"name": "mail", "kind": "gmail", "purpose": "provider", "accepts": ["bearer"],
        "linked": false, "expires_at": null, "renewable": false,
        "sign_in": {"device_url": null, "page_url": "", "token_url": "", "client_id": "client",
            "client_secret": CLIENT_SECRET, "scope": "read"}})
}

fn world() -> World {
    let device = json!({"device_url": "", "token_url": "", "client_id": "client", "scope": "read"});
    let account = |name: &str, kind: &str, purpose: &str, accepts: &[&str], sign_in: &Value| {
        json!({"name": name, "kind": kind, "purpose": purpose, "accepts": accepts,
            "linked": false, "expires_at": null, "renewable": false, "sign_in": sign_in})
    };
    let model = |name: &str| json!({"name": name, "sdk": "anthropic", "model": "model-1"});
    let profile = |name: &str, description: &str, reviewers: Value, verifier: Value| {
        json!({"name": name, "description": description, "source": "orders",
            "related": ["storefront"], "context": ["tickets", "builds"],
            "model": if verifier.is_null() { Value::Null } else { model("primary") },
            "reviewers": reviewers, "verifier": verifier, "missing_accounts": []})
    };
    World {
        consent: Consent::Agree,
        outcome: Outcome::Answered,
        lifetime: 3600,
        by_token: false,
        accounts: vec![
            account("code", "github", "provider", &["bearer"], &device),
            account("work-items", "github", "provider", &["bearer"], &device),
            account("personal", "anthropic", "model", &["bearer"], &Value::Null),
            account("cloud", "bedrock", "model", &["aws"], &Value::Null),
        ],
        profiles: vec![
            profile(
                "backend",
                "Order service and everything that calls it",
                json!([model("reviewer")]),
                model("verifier"),
            ),
            profile(
                "rules-only",
                "Rules without a model",
                json!([]),
                Value::Null,
            ),
        ],
        questions: questions::history(),
        agents: BTreeSet::new(),
        instead: Vec::new(),
        access: BTreeSet::new(),
        refresh: BTreeMap::new(),
        asked: 0,
        issued: 0,
        given: None,
    }
}

fn usage() -> Value {
    json!({
        "totals": [
            {"sdk": "anthropic", "model": "model-1", "calls": 2, "calls_without_usage": 1,
             "calls_without_estimate": 1, "input_tokens": 1200, "output_tokens": 340,
             "cache_read_tokens": 100, "cache_write_tokens": 0, "estimated_usd": 0.0123,
             "ai_credits": null},
        ],
        "calls": [
            {"question_id": questions::ANSWERED,
             "call_id": "6f1c0d52-6a39-4a4e-9d5f-0b8f6f9c2a10", "phase": "ask:1",
             "sdk": "anthropic", "model": "model-1", "status": "completed",
             "started_at": "2026-03-04T05:06:08Z", "input_tokens": 1200, "output_tokens": 340,
             "cache_read_tokens": 100, "cache_write_tokens": 0, "estimated_usd": 0.0123,
             "ai_credits": null},
        ],
    })
}
