//! A pretend Turul with a sign-in page, for journeys that need no lab.
//!
//! It keeps just enough state to be signed in to, linked, and asked questions and for
//! reviews. Its text is hostile on purpose: whatever shows it must stay harmless.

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

/// The finished review with findings that is in the history from the start.
pub const FINISHED: &str = "6f1c0d52-6a39-4a4e-9d5f-0b8f6f9c2a10";
pub const FAILED: &str = "7a2d1e63-7b4a-4b5f-8e60-1c907a0d3b21";
pub const WITHHELD: &str = "8b3e2f74-8c5b-4c60-9f71-2da18b1e4c32";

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

/// How a review or a question that was asked for ends.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Outcome {
    /// With findings, or with an answer.
    Findings,
    /// Without findings, or with an answer that nothing is known.
    Clean,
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
    pub reviews: Vec<Value>,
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
    api(world, request, &call)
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

fn api(world: &mut World, request: &Request, call: &str) -> Answer {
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
        ("POST", ["v1", "reviews"]) => {
            let review = submitted(&request.json(), world.reviews.len());
            world.reviews.insert(0, review.clone());
            Answer::json(202, &review)
        }
        ("GET", ["v1", "reviews"]) => {
            let details = ["request", "workspace_revision", "pins", "result"];
            page(request, "reviews", world.reviews.iter(), &details)
        }
        ("GET", ["v1", "usage"]) => Answer::json(200, &usage()),
        (_, ["v1", "reviews", id, rest @ ..]) => {
            let outcome = world.outcome;
            let review = world.reviews.iter_mut().find(|r| r["id"] == **id);
            let Some(review) = review else {
                return Answer::error(404, "not_found", "there is no such review");
            };
            about_review(request, rest, review, outcome)
                .unwrap_or_else(|| Answer::error(404, "not_found", call))
        }
        _ => questions::api(world, request, &parts),
    }
}

/// The part of a list that was asked for, without what only one of them has.
pub(crate) fn page<'a>(
    request: &Request,
    name: &str,
    all: impl Iterator<Item = &'a Value>,
    details: &[&str],
) -> Answer {
    let number = |field: &str| request.field(field).and_then(|text| text.parse().ok());
    let (limit, start) = (number("limit").unwrap_or(20), number("before").unwrap_or(0));
    let mut rest: Vec<_> = all.skip(start).cloned().collect();
    let more = rest.len() > limit;
    rest.truncate(limit);
    for one in &mut rest {
        let fields = one.as_object_mut().expect("everything listed is an object");
        fields.retain(|field, _| !details.contains(&&**field));
    }
    let next = more.then(|| (start + limit).to_string());
    Answer::json(200, &json!({name: rest, "next": next}))
}

fn about_review(
    request: &Request,
    rest: &[&str],
    review: &mut Value,
    outcome: Outcome,
) -> Option<Answer> {
    let finished = review["finished_at"].is_string();
    Some(match (request.method.as_str(), rest) {
        ("GET", []) => {
            advance(review, outcome);
            Answer::json(200, review)
        }
        ("POST", ["cancel"]) if finished => {
            Answer::error(409, "conflict", "the review has already finished")
        }
        ("POST", ["cancel"]) => {
            review["state"] = json!("cancelled");
            review["finished_at"] = json!("2026-03-04T05:07:00Z");
            Answer::text(204, "")
        }
        ("GET", [_]) if review["result"].is_null() => {
            Answer::error(409, "no_result", "the review has no result")
        }
        ("GET", ["context"]) => Answer::json(200, &context()),
        ("GET", ["diff"]) => Answer::json(200, &diff(request)),
        ("GET", ["graph"]) => Answer::json(200, &graph()),
        ("GET", ["evidence"]) => Answer::json(200, &evidence()),
        _ => return None,
    })
}

/// Moves a review one state further each time somebody looks.
fn advance(review: &mut Value, outcome: Outcome) {
    let end = |review: &mut Value, state: &str| {
        review["state"] = json!(state);
        review["finished_at"] = json!("2026-03-04T05:07:00Z");
    };
    match (review["state"].as_str(), outcome) {
        (Some("queued"), _) => review["state"] = json!("running"),
        (Some("running"), Outcome::Endless) => {}
        (Some("running"), Outcome::Failure) => {
            end(review, "failed");
            review["failure"] = json!(format!("the source could not be read {HOSTILE}"));
        }
        (Some("running"), Outcome::Clean) => {
            end(review, "completed");
            review["findings"] = json!(0);
            review["result"] = clean_result();
        }
        (Some("running"), Outcome::Findings) => {
            end(review, "completed");
            review["findings"] = json!(2);
            review["result"] = result();
        }
        _ => {}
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
        outcome: Outcome::Findings,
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
        reviews: vec![finished(), failed(), withheld()],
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

fn review(id: &str, state: &str, title: &str) -> Value {
    json!({
        "id": id, "profile": "backend", "title": title, "state": state,
        "created_at": "2026-03-04T05:06:07Z", "finished_at": "2026-03-04T05:06:37Z",
        "failure": null, "findings": null, "withheld": false,
        "request": {"profile": "backend", "selection": {"change": 101}},
        "workspace_revision": "r1", "pins": [], "result": null,
    })
}

fn finished() -> Value {
    let mut review = review(FINISHED, "completed", "Remove the orders endpoint");
    review["findings"] = json!(2);
    review["pins"] = json!([
        {"source": "orders", "base": "1111111", "head": "2222222", "role": "primary"},
        {"source": "storefront", "base": "3333333", "head": "3333333", "role": "related"},
    ]);
    review["result"] = result();
    review
}

fn failed() -> Value {
    let mut review = review(FAILED, "failed", &format!("Hostile {HOSTILE} title"));
    review["failure"] = json!(format!("the source \"orders\" denied access {HOSTILE}"));
    review
}

fn withheld() -> Value {
    let mut review = review(WITHHELD, "completed", "");
    review["withheld"] = json!(true);
    review
}

fn submitted(request: &Value, number: usize) -> Value {
    let id = format!("{number:08x}-0000-4000-8000-000000000000");
    let title = match &request["selection"]["change"] {
        Value::Null => "uncommitted work".to_owned(),
        change => format!("Change {change}"),
    };
    let mut review = review(&id, "queued", &title);
    review["profile"] = request["profile"].clone();
    review["request"] = request.clone();
    review["finished_at"] = Value::Null;
    review
}

fn finding(fingerprint: &str, basis: &str, severity: &str, title: &str) -> Value {
    json!({
        "fingerprint": fingerprint, "rule": "endpoint_removed", "category": "contracts",
        "severity": severity, "confidence": "high", "basis": basis, "disputed": false,
        "title": title,
        "explanation": "The storefront still calls GET /orders/{id}.\nIt will get a 404.",
        "how_to_verify": "Call the endpoint after the deployment.",
        "rollout": ["primary-first", "combined"],
        "evidence": [
            {"role": "change", "side": "base", "source": "orders", "revision": "1111111",
             "path": "src/OrdersController.cs", "line": 3, "end_line": 4,
             "symbol": "OrdersController.Get", "entity": "http:GET /orders/{}",
             "note": "the removed endpoint"},
            {"role": "dependent", "side": "head", "source": "storefront", "revision": "3333333",
             "path": "src/api.ts", "line": 12, "end_line": 12, "symbol": "loadOrder",
             "entity": "http:GET /orders/{}", "note": "still calls it"},
        ],
        "assessments": [
            {"model": "verifier", "phase": "verify", "verdict": "stands", "reason": "It is called."},
        ],
    })
}

fn result() -> Value {
    json!({
        "findings": [
            finding("aaaa1111", "deterministic", "critical", "The storefront calls a removed endpoint"),
            finding("bbbb2222", "model", "medium", &format!("Hostile {HOSTILE} finding")),
        ],
        "dismissed": [finding("cccc3333", "model", "low", "A refuted claim")],
        "signals": [finding("dddd4444", "model", "high", "A possible race that nobody settled")],
        "coverage": {
            "sources": [
                {"source": "orders", "side": "head", "analyzed": 12, "unsupported": 3,
                 "unparsed": ["src/Broken.cs"], "oversized": ["data/big.json"]},
                {"source": "storefront", "side": "head", "analyzed": 8, "unsupported": 0,
                 "unparsed": [], "oversized": []},
            ],
            "passes": [
                {"phase": "review", "name": "contracts", "model": "reviewer",
                 "status": "completed", "detail": ""},
                {"phase": "review", "name": "concurrency", "model": "reviewer",
                 "status": "failed", "detail": "the model did not answer"},
                {"phase": "review", "name": "data", "model": "reviewer",
                 "status": "skipped", "detail": "nothing in this change to examine"},
            ],
            "unresolved_calls": 4,
            "context_gaps": ["builds: the build server did not answer"],
            "limitations": ["Calls through reflection are not followed."],
        },
        "stats": {"files": 2, "entities_added": 1, "entities_removed": 1, "entities_changed": 3,
            "links_checked": 9},
        "usage_complete": false,
    })
}

fn clean_result() -> Value {
    json!({
        "findings": [], "dismissed": [], "signals": [],
        "coverage": {"sources": [], "passes": [], "unresolved_calls": 0, "context_gaps": [],
            "limitations": []},
        "stats": {"files": 1, "entities_added": 0, "entities_removed": 0, "entities_changed": 1,
            "links_checked": 2},
        "usage_complete": true,
    })
}

fn context() -> Value {
    json!({
        "facts": [
            {"provider": "tickets", "kind": "work_item", "title": format!("Ticket {HOSTILE}"),
             "reference": "SHOP-7", "attributes": {"state": "Doing", "points": 3},
             "text": "Remove the old endpoint.", "signal": "work_open", "source": "orders",
             "keys": ["SHOP-7"], "keys_complete": true, "observed_at": "2026-03-04T05:06:07Z",
             "sensitive": false, "redacted": 1},
        ],
        "gaps": ["builds: the build server did not answer"],
    })
}

fn diff(request: &Request) -> Value {
    let source = request.field("source").unwrap_or("orders".into());
    let second = request.field("path").as_deref() == Some("src/Startup.cs");
    let row = |kind: &str, base: Option<(u64, &str)>, head: Option<(u64, &str)>, found: &[&str]| {
        json!({"kind": kind, "base_line": base.map(|b| b.0), "base_text": base.map(|b| b.1),
            "head_line": head.map(|h| h.0), "head_text": head.map(|h| h.1), "findings": found})
    };
    json!({
        "source": source,
        "files": [
            {"path": "src/OrdersController.cs", "status": "modified", "findings": 1},
            {"path": "src/Startup.cs", "status": "added", "findings": 0},
        ],
        "selected": u8::from(second),
        "rows": [
            row("same", Some((1, "class OrdersController")), Some((1, "class OrdersController")), &[]),
            row("removed", Some((3, "  [HttpGet(\"/orders/{id}\")]")), None, &["aaaa1111"]),
            row("changed", Some((4, "  Order Get(int id)")), Some((3, "  Order Find(int id)")), &[]),
            row("gap", None, None, &[]),
            row("added", None, Some((40, &format!("  // {HOSTILE}"))), &[]),
        ],
        "truncated": false,
        "note": "Only the part around the changes is shown.",
    })
}

fn graph() -> Value {
    let node = |id: &str, source: &str, kind: &str, name: &str, change: &str| {
        json!({"id": id, "source": source, "side": "head", "kind": kind, "name": name,
            "language": "csharp", "path": "src/file", "line": 3, "change": change})
    };
    let edge = |origin: &str, target: &str, kind: &str, resolution: &str| {
        json!({"origin": origin, "target": target, "kind": kind, "resolution": resolution,
            "path": "src/file", "line": 5})
    };
    json!({
        "nodes": [
            node("n1", "orders", "endpoint", "GET /orders/{}", "removed"),
            node("n2", "orders", "method", "OrdersController.Get", "changed"),
            node("n3", "storefront", "function", "loadOrder", "unchanged"),
        ],
        "edges": [edge("n2", "n1", "handles", "exact"), edge("n3", "n1", "request", "inferred")],
        "truncated": false,
        "expires_at": "2026-04-04T05:06:07Z",
    })
}

fn evidence() -> Value {
    json!({
        "findings": [
            {"finding": "f1", "rule": "endpoint_removed", "category": "contracts",
             "severity": "critical", "confidence": "high", "basis": "deterministic",
             "disputed": false, "rollout": ["primary-first"], "facts": ["n1"]},
        ],
        "facts": [{"id": "n1", "kind": "endpoint", "removed": true}],
        "sources": [{"id": "s1", "role": "primary", "changed": true}],
        "notice": "names_paths_and_source_withheld",
    })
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
            {"review_id": FINISHED, "call_id": WITHHELD, "phase": "review", "sdk": "anthropic",
             "model": "model-1", "status": "completed", "started_at": "2026-03-04T05:06:08Z",
             "input_tokens": 1200, "output_tokens": 340, "cache_read_tokens": 100,
             "cache_write_tokens": 0, "estimated_usd": 0.0123, "ai_credits": null},
        ],
    })
}
