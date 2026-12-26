//! The SDK against scripted servers on loopback: what it sends, where it sends it and
//! what it makes of answers that are wrong, hostile or missing.

use std::path::Path;
use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use serde_json::json;
use turul_sdk::accounts::{LinkGroup, LinkPlan};
use turul_sdk::models::{Operator, ReviewState, Tool};
use turul_sdk::requests::{
    AgentSession, Credential, MAX_ROOM, MAX_TASK, MIN_ROOM, NewCondition, NewLookup,
    NewPendingFile, NewQuestion, NewReview, NewSelection,
};
use turul_sdk::text::is_hostile;
use turul_sdk::tokens::Session;
use turul_sdk::{
    Client, Error, Kind, MemoryStore, Prompt, ReviewName, Secret, Server, Stop, TokenStore,
};
use turul_testkit::browser::{browse, visit};
use turul_testkit::questions::{ANSWERED, FOLLOWED, HIDDEN, UNANSWERED};
use turul_testkit::turul::{CLIENT_SECRET, Consent, FAILED, FINISHED, Outcome, by_page};
use turul_testkit::{Answer, Authority, Request, Scratch, Stub, Turul};

const TOKEN: &str = "access-secret";

fn client(url: &str, ca: Option<&Path>) -> (Client, Arc<MemoryStore>) {
    let store = Arc::new(MemoryStore::default());
    let server = Server::new(url, ca).unwrap();
    (Client::new(server, store.clone()), store)
}

/// A client that is signed in without anybody having agreed to it.
fn signed_in(url: &str) -> (Client, Arc<MemoryStore>) {
    let (client, store) = client(url, None);
    store.save(url, &session(TOKEN, None)).unwrap();
    (client, store)
}

fn session(token: &str, expires_at: Option<&str>) -> Session {
    Session {
        access_token: Secret::new(token),
        expires_at: expires_at.map(|time| time.parse().unwrap()),
        renewal: None,
    }
}

fn scripted(answer: impl Fn(&Request) -> Answer + Send + Sync + 'static) -> Stub {
    Stub::http(answer)
}

fn agreeing(client: &Client) -> Result<Prompt, Error> {
    let mut prompt = None;
    client.sign_in(&mut |shown| prompt = Some(shown.clone()), &Stop::default())?;
    Ok(prompt.expect("the person was shown a code"))
}

fn harmless(text: &str) {
    assert!(!text.chars().any(is_hostile), "{text:?}");
}

// --- redirects, certificates and origins -----------------------------------------------

#[test]
fn a_redirect_is_reported_and_the_token_goes_nowhere_else() {
    let elsewhere = scripted(|_| Answer::json(200, &json!({})));
    let target = format!("{}/v1/me", elsewhere.url());
    for status in [301, 302, 303, 307, 308] {
        let target = target.clone();
        let server = scripted(move |_| Answer::text(status, "").with("location", &target));
        let (client, _) = signed_in(server.url());
        let error = client.me().unwrap_err();
        assert_eq!(error.kind, Kind::Protocol, "{status}");
        assert!(error.message.contains("redirect"), "{error}");
        assert_eq!(server.requests().len(), 1);
    }
    assert!(elsewhere.requests().is_empty());
}

#[test]
fn only_the_configured_authority_can_vouch_for_the_server() {
    let (right, wrong) = (Authority::new(), Authority::new());
    let scratch = Scratch::new("tls");
    let right_file = scratch.write("right.pem", right.pem());
    let wrong_file = scratch.write("wrong.pem", wrong.pem());
    let server = Stub::https(&right, |_| Answer::json(200, &json!({"status": "ok"})));

    let (trusting, _) = client(server.url(), Some(&right_file));
    assert!(trusting.health().is_ok());
    for ca in [None, Some(wrong_file.as_path())] {
        let (client, store) = client(server.url(), ca);
        store.save(server.url(), &session(TOKEN, None)).unwrap();
        let error = client.me().unwrap_err();
        assert_eq!(error.kind, Kind::Unavailable);
        assert_eq!(error.code, "untrusted", "{error}");
        assert!(error.message.contains("TURUL_CA_FILE"), "{error}");
    }
    assert_eq!(server.requests().len(), 1, "no request reached a stranger");
}

#[test]
fn a_certificate_for_another_name_is_refused() {
    let authority = Authority::new();
    let file = Scratch::new("tls");
    let file = (file.write("ca.pem", authority.pem()), file);
    let server = Stub::https(&authority, |_| Answer::json(200, &json!({"status": "ok"})));
    let other = server.url().replace("127.0.0.1", "127.0.0.2");
    let (client, _) = client(&other, Some(&file.0));
    // Some systems do not answer on 127.0.0.2; what counts is that nothing succeeds.
    assert_eq!(client.health().unwrap_err().kind, Kind::Unavailable);
    assert!(server.requests().is_empty());
}

#[test]
fn a_private_authority_also_serves_the_sign_in_page() {
    let authority = Authority::new();
    let scratch = Scratch::new("tls");
    let file = scratch.write("ca.pem", authority.pem());
    let login = Stub::https(&authority, |request| {
        let host = request.header("host").unwrap();
        let page = format!("https://{host}");
        match request.path.as_str() {
            "/device" => Answer::json(
                200,
                &json!({"device_code": "d", "user_code": "C", "verification_uri": page,
                    "expires_in": "60", "interval": "0.1"}),
            ),
            "/token" => Answer::json(200, &json!({"access_token": TOKEN, "expires_in": "60"})),
            _ => Answer::json(
                200,
                &json!({"issuer": page, "token_endpoint": format!("{page}/token"),
                    "device_authorization_endpoint": format!("{page}/device")}),
            ),
        }
    });
    let issuer = login.url().to_owned();
    let server = Stub::https(&authority, move |request| match request.path.as_str() {
        "/v1/auth" => Answer::json(
            200,
            &json!({"method": "oidc", "issuer": issuer, "client_id": "c", "scope": "openid"}),
        ),
        _ => Answer::json(200, &me()),
    });
    let (client, store) = client(server.url(), Some(&file));
    agreeing(&client).unwrap();
    assert!(
        store
            .load(server.url())
            .unwrap()
            .unwrap()
            .expires_at
            .is_some()
    );
    assert_eq!(server.asked("/v1/me")[0].bearer(), Some(TOKEN));
    let sent_there = login.requests();
    assert!(
        sent_there
            .iter()
            .all(|r| r.header("authorization").is_none())
    );
}

#[test]
fn a_server_that_is_gone_is_unavailable() {
    let server = scripted(|_| Answer::text(200, ""));
    let url = server.url().to_owned();
    drop(server);
    std::thread::sleep(Duration::from_millis(100));
    let (client, _) = signed_in(&url);
    let error = client.me().unwrap_err();
    assert_eq!(error.kind, Kind::Unavailable, "{error}");
}

#[test]
fn a_dropped_connection_is_tried_again_only_when_nothing_can_start_twice() {
    let count = Arc::new(AtomicU32::new(0));
    let counted = Arc::clone(&count);
    let server = scripted(move |request| {
        if counted.fetch_add(1, Ordering::SeqCst).is_multiple_of(2) {
            return Answer::hang_up();
        }
        match request.path.as_str() {
            "/v1/reviews" => Answer::json(202, &queued()),
            _ => Answer::json(200, &me()),
        }
    });
    let (client, _) = signed_in(server.url());
    assert!(client.me().is_ok());
    let review = NewReview::new("backend", NewSelection::change(1));
    client.submit(&review, None).unwrap();
    let keys: Vec<_> = server
        .asked("/v1/reviews")
        .iter()
        .map(|request| request.header("idempotency-key").unwrap().to_owned())
        .collect();
    assert_eq!(keys.len(), 2);
    assert_eq!(keys[0], keys[1], "the server can tell that it is the same");
    let error = client.check("code").unwrap_err();
    assert_eq!(error.kind, Kind::Unavailable);
    assert_eq!(server.asked("/v1/accounts/code/check").len(), 1);
}

// --- answers that are wrong ------------------------------------------------------------

#[test]
fn every_error_code_has_a_kind_and_keeps_its_harmless_message() {
    let known = [
        (422, "invalid", Kind::Invalid),
        (413, "too_large", Kind::Invalid),
        (403, "denied", Kind::Denied),
        (403, "profile_denied", Kind::Denied),
        (403, "provider_denied", Kind::Denied),
        (403, "context_changed", Kind::Denied),
        (403, "upstream_denied", Kind::Denied),
        (403, "account_not_linked", Kind::Denied),
        (403, "account_expired", Kind::Denied),
        (403, "account_refused", Kind::Denied),
        (403, "account_unreadable", Kind::Denied),
        (404, "not_found", Kind::NotFound),
        (405, "method_not_allowed", Kind::Protocol),
        (408, "too_slow", Kind::Unavailable),
        (409, "conflict", Kind::Conflict),
        (409, "no_result", Kind::Conflict),
        (409, "too_many_jobs", Kind::Conflict),
        (409, "not_answered", Kind::Conflict),
        (409, "too_many_lookups", Kind::Conflict),
        (410, "expired", Kind::Expired),
        (500, "internal", Kind::Unavailable),
        (500, "privacy_rejected", Kind::Unavailable),
        (503, "unavailable", Kind::Unavailable),
        (503, "still_reading", Kind::Unavailable),
        (503, "busy", Kind::Unavailable),
        (503, "too_large", Kind::Unavailable),
    ];
    for (status, code, kind) in known {
        let server = scripted(move |_| {
            Answer::error(status, code, "no\u{1b}[2J way\r\nerror: \u{202e}fake")
        });
        let (client, _) = signed_in(server.url());
        let error = client.me().unwrap_err();
        assert_eq!((error.kind, &*error.code), (kind, code));
        harmless(&error.message);
        assert!(!error.message.contains('\n') && error.message.contains("way"));
    }
}

#[test]
fn answers_outside_the_contract_are_never_taken_for_good_ones() {
    let mut unknown_state = queued();
    unknown_state["state"] = json!("exploded");
    let bodies = [
        Answer::text(200, ""),
        Answer::text(200, "<html>\u{1b}[2J</html>"),
        Answer::text(200, "{\"subject\": 5}"),
        Answer::text(200, "null"),
        Answer::text(200, vec![0xff, 0xfe, 0x00]),
        Answer::json(200, &json!([me()])),
        Answer::json(204, &json!(null)),
        Answer::json(200, &json!({"reviews": [unknown_state], "next": null})),
    ];
    for body in bodies {
        let answer = body.clone();
        let server = scripted(move |_| answer.clone());
        let (client, _) = signed_in(server.url());
        for error in [
            client.me().unwrap_err(),
            client.reviews(5, None).unwrap_err(),
        ] {
            assert_eq!(error.kind, Kind::Protocol, "{body:?}: {error}");
            harmless(&error.message);
        }
    }
}

#[test]
fn an_error_page_of_a_proxy_is_explained_without_its_content() {
    let server = scripted(|_| Answer::text(502, "<h1>Bad gateway\u{1b}[2J</h1>"));
    let (client, _) = signed_in(server.url());
    let error = client.me().unwrap_err();
    assert_eq!(error.kind, Kind::Unavailable);
    assert_eq!(error.message, "the server answered with HTTP status 502");
}

#[test]
fn an_endless_answer_is_cut_off() {
    let server = scripted(|_| Answer::text(200, vec![b' '; 65 * 1024 * 1024]));
    let (client, _) = signed_in(server.url());
    let error = client.me().unwrap_err();
    assert_eq!(error.kind, Kind::Protocol);
    assert!(error.message.contains("more than 64 MB"), "{error}");
}

#[test]
fn evidence_with_anything_unexpected_is_refused() {
    let world = Turul::start();
    let (client, store) = client(world.url(), None);
    let token = world.world().issue();
    store.save(world.url(), &session(&token, None)).unwrap();
    let id = FINISHED.parse().unwrap();
    assert!(client.evidence(id).is_ok());
    let leak = json!({"findings": [], "facts": [], "sources": [],
        "notice": "names_paths_and_source_withheld", "title": "secret project"});
    world.world().answer(
        &format!("GET /v1/reviews/{FINISHED}/evidence"),
        Answer::json(200, &leak),
    );
    let error = client.evidence(id).unwrap_err();
    assert_eq!(error.kind, Kind::Protocol);
    assert!(!error.message.contains("secret project"));
}

#[test]
fn not_ready_is_an_answer_and_no_failure() {
    let server = scripted(|_| {
        let checks = json!({"status": "unavailable", "checks": {"database": false}});
        Answer::json(503, &checks)
    });
    let (client, _) = client(server.url(), None);
    let ready = client.ready().unwrap();
    assert_eq!(ready.checks.into_values().collect::<Vec<_>>(), [false]);
}

// --- signing in ------------------------------------------------------------------------

#[test]
fn signing_in_shows_a_code_and_stores_what_the_server_accepts() {
    let world = Turul::start();
    let (client, store) = client(world.url(), None);
    assert!(!client.has_sign_in().unwrap());
    assert_eq!(client.me().unwrap_err().kind, Kind::NotSignedIn);
    assert!(world.stub.asked("/v1/me").is_empty(), "nothing to ask with");

    let prompt = agreeing(&client).unwrap();
    assert_eq!(prompt.code.unwrap(), "WDJB-MJHT");
    assert!(prompt.page.ends_with("/login/approve"));
    assert_eq!(client.me().unwrap().subject, "alice");
    let session = store.load(world.url()).unwrap().unwrap();
    let renewal = session.renewal.unwrap();
    assert_eq!(renewal.token_url, format!("{}/login/token", world.url()));
}

#[test]
fn signing_out_forgets_the_tokens_here_and_there() {
    let world = Turul::start();
    let (client, _) = client(world.url(), None);
    agreeing(&client).unwrap();
    assert!(client.sign_out().unwrap());
    assert!(!client.has_sign_in().unwrap());
    let revoked = world.stub.asked("/login/revoke");
    assert_eq!(revoked[0].field("token").unwrap(), "refresh-secret-1");
    assert!(!client.sign_out().unwrap());
}

#[test]
fn refusing_or_stopping_a_sign_in_stores_nothing() {
    let world = Turul::start();
    let (client, _) = client(world.url(), None);
    world.world().consent = Consent::Refuse;
    assert_eq!(agreeing(&client).unwrap_err().kind, Kind::Denied);

    world.world().consent = Consent::Wait;
    let stop = Stop::default();
    let stopped = stop.clone();
    let error = client.sign_in(&mut |_| stopped.stop(), &stop).unwrap_err();
    assert_eq!(error.kind, Kind::Stopped);
    assert!(!client.has_sign_in().unwrap());
}

#[test]
fn a_sign_in_that_the_server_does_not_accept_is_not_stored() {
    let world = Turul::start();
    let denied = Answer::error(403, "denied", "you are in no group");
    world.world().answer("GET /v1/me", denied);
    let (client, _) = client(world.url(), None);
    assert_eq!(agreeing(&client).unwrap_err().kind, Kind::Denied);
    assert!(!client.has_sign_in().unwrap());
}

#[test]
fn the_sign_in_follows_what_the_identity_provider_says() {
    let step = Arc::new(AtomicU32::new(0));
    let server = scripted(move |request| {
        let page = format!("http://{}", request.header("host").unwrap());
        match request.path.as_str() {
            "/v1/auth" => Answer::json(
                200,
                &json!({"method": "oidc", "issuer": page, "client_id": "c", "scope": "s p"}),
            ),
            "/device" => {
                assert_eq!(request.field("scope").unwrap(), "s p");
                Answer::json(
                    200,
                    &json!({"device_code": "d&1", "user_code": "A\u{1b}[2JB",
                        "verification_uri": page, "expires_in": 100, "interval": 0.1}),
                )
            }
            "/token" => {
                assert_eq!(request.field("device_code").unwrap(), "d&1");
                match step.fetch_add(1, Ordering::SeqCst) {
                    // GitHub reports a pending sign-in with status 200.
                    0 => Answer::json(200, &json!({"error": "authorization_pending"})),
                    1 => Answer::text(503, "busy"),
                    _ => Answer::json(200, &json!({"access_token": TOKEN})),
                }
            }
            "/v1/me" => Answer::json(200, &me()),
            _ => Answer::json(
                200,
                &json!({"issuer": page, "token_endpoint": format!("{page}/token"),
                    "device_authorization_endpoint": format!("{page}/device")}),
            ),
        }
    });
    let (client, _) = client(server.url(), None);
    let prompt = agreeing(&client).unwrap();
    harmless(&prompt.code.unwrap());
    assert_eq!(server.asked("/token").len(), 3);
}

#[test]
fn a_misleading_identity_provider_is_refused() {
    let cases = [
        (json!({"issuer": "http://localhost:1"}), "different issuer"),
        (
            json!({"device_authorization_endpoint": "http://login.example/device"}),
            "https",
        ),
        (
            json!({"token_endpoint": "ftp://login.example"}),
            "web address",
        ),
        (
            json!({"device_authorization_endpoint": null}),
            "device code",
        ),
    ];
    for (change, reason) in cases {
        let server = scripted(move |request| {
            let page = format!("http://{}", request.header("host").unwrap());
            if request.path == "/v1/auth" {
                let about = json!({"method": "oidc", "issuer": page, "client_id": "c"});
                return Answer::json(200, &about);
            }
            let mut found = json!({"issuer": page, "token_endpoint": format!("{page}/token"),
                "device_authorization_endpoint": format!("{page}/device")});
            for (name, value) in change.as_object().unwrap() {
                found[name] = value.clone();
            }
            Answer::json(200, &found)
        });
        let (client, _) = client(server.url(), None);
        let error = agreeing(&client).unwrap_err();
        assert_eq!(error.kind, Kind::Protocol, "{error}");
        assert!(error.message.contains(reason), "{error}");
    }
}

#[test]
fn an_unusable_token_answer_is_not_quoted() {
    let world = Turul::start();
    let leaky = Answer::text(200, "{\"access_token\": 5, \"note\": \"very-secret\"}");
    world.world().answer("POST /login/token", leaky);
    let (client, _) = client(world.url(), None);
    let error = agreeing(&client).unwrap_err();
    assert_eq!(error.kind, Kind::Protocol);
    assert!(!error.message.contains("very-secret"));
}

#[test]
fn a_server_without_a_sign_in_page_takes_a_typed_token() {
    let world = Turul::start();
    world.world().by_token = true;
    let token = world.world().issue();
    let (client, _) = client(world.url(), None);
    for wrong in ["", "two words", "line\nbreak"] {
        let error = client.sign_in_with_token(Secret::new(wrong)).unwrap_err();
        assert_eq!(error.kind, Kind::Invalid);
    }
    let error = client.sign_in_with_token(Secret::new("guess")).unwrap_err();
    assert_eq!(error.kind, Kind::NotSignedIn);
    assert!(!client.has_sign_in().unwrap());
    client.sign_in_with_token(Secret::new(token)).unwrap();
    assert!(client.me().is_ok());
}

// --- tokens that end -------------------------------------------------------------------

#[test]
fn an_expired_token_is_renewed_once_and_the_new_one_is_stored() {
    let world = Turul::start();
    world.world().lifetime = 5;
    let (client, store) = client(world.url(), None);
    agreeing(&client).unwrap();
    let before = store.load(world.url()).unwrap().unwrap();
    world.world().lifetime = 3600;
    client.me().unwrap();
    let after = store.load(world.url()).unwrap().unwrap();
    assert_ne!(before.access_token, after.access_token);
    assert_ne!(
        before.renewal.unwrap().refresh_token,
        after.renewal.unwrap().refresh_token
    );
    client.me().unwrap();
    let renewals = world.stub.asked("/login/token");
    let renewals = renewals
        .iter()
        .filter(|request| request.field("grant_type").as_deref() == Some("refresh_token"));
    assert_eq!(renewals.count(), 1);
}

#[test]
fn a_token_that_the_server_no_longer_accepts_is_renewed() {
    let world = Turul::start();
    let (client, _) = client(world.url(), None);
    agreeing(&client).unwrap();
    world.world().end_sign_ins(false);
    assert_eq!(client.me().unwrap().subject, "alice");
}

#[test]
fn many_threads_renew_only_once() {
    let world = Turul::start();
    world.world().lifetime = 5;
    let (client, _) = client(world.url(), None);
    agreeing(&client).unwrap();
    world.world().lifetime = 3600;
    std::thread::scope(|scope| {
        for _ in 0..8 {
            scope.spawn(|| client.me().unwrap());
        }
    });
    // One request for the sign-in was still pending, one succeeded, one renewed.
    assert_eq!(world.stub.asked("/login/token").len(), 3);
}

/// Renewing ends the old access token too, so one client can find its token refused
/// because of another.
#[test]
fn clients_that_run_at_once_never_spend_a_refresh_token_twice() {
    let world = Turul::start();
    let (first, store) = client(world.url(), None);
    agreeing(&first).unwrap();
    let clients: Vec<_> = (0..6)
        .map(|_| Client::new(Server::new(world.url(), None).unwrap(), store.clone()))
        .collect();
    for _ in 0..5 {
        world.world().end_sign_ins(false);
        std::thread::scope(|scope| {
            for client in &clients {
                scope.spawn(|| (0..4).for_each(|_| drop(client.me().unwrap())));
            }
        });
    }
    let renewals = world.stub.asked("/login/token").into_iter();
    let renewals = renewals.filter(|r| r.field("grant_type").as_deref() == Some("refresh_token"));
    assert_eq!(renewals.count(), 5);
}

/// Refresh tokens work once. A client without the shared lock can still spend one first.
#[test]
fn a_refresh_token_spent_by_another_client_is_recovered_from() {
    let world = Turul::start();
    let (client, store) = client(world.url(), None);
    agreeing(&client).unwrap();
    let ours = store.load(world.url()).unwrap().unwrap();
    let token = world.world().issue();
    let mut theirs = session(&token, None);
    theirs.renewal = ours.renewal.clone();
    theirs.renewal.as_mut().unwrap().refresh_token = Secret::new("theirs");
    world.world().end_sign_ins(true);
    world.world().allow(&token);
    // The other client finishes while ours is being told that its token is spent.
    let (late, url) = (store.clone(), world.url().to_owned());
    let spent =
        Answer::json(400, &json!({"error": "invalid_grant"})).after(Duration::from_millis(400));
    world.world().answer("POST /login/token", spent);
    std::thread::scope(|scope| {
        scope.spawn(|| {
            std::thread::sleep(Duration::from_millis(150));
            late.save(&url, &theirs).unwrap();
        });
        assert_eq!(client.me().unwrap().subject, "alice");
    });
    assert_eq!(store.load(world.url()).unwrap(), Some(theirs));
}

#[test]
fn a_revoked_sign_in_ends_and_is_forgotten() {
    let world = Turul::start();
    let (client, _) = client(world.url(), None);
    agreeing(&client).unwrap();
    world.world().end_sign_ins(true);
    assert_eq!(client.me().unwrap_err().kind, Kind::NotSignedIn);
    assert!(!client.has_sign_in().unwrap());
}

#[test]
fn an_unreachable_identity_provider_does_not_end_the_sign_in() {
    let world = Turul::start();
    let (client, _) = client(world.url(), None);
    agreeing(&client).unwrap();
    world.world().end_sign_ins(false);
    let busy = Answer::text(503, "busy");
    world.world().answer("POST /login/token", busy);
    assert_eq!(client.me().unwrap_err().kind, Kind::Unavailable);
    assert!(client.has_sign_in().unwrap());
}

#[test]
fn an_expired_typed_token_asks_for_a_new_sign_in() {
    let world = Turul::start();
    let (client, store) = client(world.url(), None);
    let old = session("old", Some("2020-01-01T00:00:00Z"));
    store.save(world.url(), &old).unwrap();
    assert_eq!(client.me().unwrap_err().kind, Kind::NotSignedIn);
    assert!(world.stub.asked("/v1/me").is_empty());
}

#[test]
fn a_sign_in_is_never_used_for_another_server() {
    let (one, two) = (Turul::start(), Turul::start());
    let store = Arc::new(MemoryStore::default());
    let client_for =
        |turul: &Turul| Client::new(Server::new(turul.url(), None).unwrap(), store.clone());
    agreeing(&client_for(&one)).unwrap();
    assert_eq!(client_for(&two).me().unwrap_err().kind, Kind::NotSignedIn);
    assert!(two.stub.requests().is_empty());
}

// --- accounts --------------------------------------------------------------------------

#[test]
fn one_sign_in_links_every_account_that_shares_it() {
    let world = Turul::start();
    let (client, _) = client(world.url(), None);
    agreeing(&client).unwrap();
    let plan = LinkPlan::new(&client.accounts().unwrap(), &[]).unwrap();
    assert_eq!(plan.sign_ins.len(), 1);
    let linked = client
        .link_group(&plan.sign_ins[0], &mut |_| {}, &Stop::default())
        .unwrap();
    assert!(linked.len() == 2 && linked.iter().all(|one| one.outcome.is_ok()));
    assert_eq!(world.stub.asked("/provider/device").len(), 1);
    let sent = world.stub.asked("/v1/accounts/code")[0].json();
    assert_eq!(sent["kind"], "bearer");
    assert!(sent["refresh_token"].is_string() && sent["expires_at"].is_string());

    client.check("code").unwrap();
    client.unlink("code").unwrap();
    assert_eq!(client.check("code").unwrap_err().kind, Kind::Denied);
}

/// Somebody who can link an account on a page, after a change to how that is done.
fn with_a_page(change: serde_json::Value) -> (Turul, Client) {
    let world = Turul::start();
    let mut account = by_page();
    for (name, value) in change.as_object().unwrap() {
        account["sign_in"][name] = value.clone();
    }
    world.world().accounts.push(account);
    let (client, _) = client(world.url(), None);
    agreeing(&client).unwrap();
    (world, client)
}

/// Links that account, with somebody at the browser of this computer.
fn link_by_page(client: &Client, browser: impl Fn(&str) + Sync) -> Result<Prompt, Error> {
    let plan = LinkPlan::new(&client.accounts().unwrap(), &["mail".into()]).unwrap();
    let mut prompt = None;
    let linked = std::thread::scope(|scope| {
        let mut show = |shown: &Prompt| {
            prompt = Some(shown.clone());
            let (page, browser) = (shown.page.raw().to_owned(), &browser);
            scope.spawn(move || browser(&page));
        };
        client.link_group(&plan.sign_ins[0], &mut show, &Stop::default())
    })?;
    assert_eq!(linked.len(), 1);
    linked.into_iter().try_for_each(|one| one.outcome)?;
    Ok(prompt.expect("the person was shown a page"))
}

#[test]
fn an_account_without_codes_is_linked_on_a_page_of_this_computer() {
    let (world, client) = with_a_page(json!({}));
    let prompt = link_by_page(&client, |page| {
        assert!(browse(page).contains("go back to Turul"));
    })
    .unwrap();
    assert_eq!((prompt.code, prompt.direct_page), (None, None));
    assert!(prompt.page.starts_with("http://127.0.0.1:"));
    let sent = world.stub.asked("/v1/accounts/mail")[0].json();
    assert_eq!(sent["kind"], "bearer");
    assert!(sent["refresh_token"].is_string() && sent["expires_at"].is_string());

    let asked = &world.stub.asked("/provider/page")[0];
    assert_eq!(asked.field("scope").unwrap(), "read");
    // The secret and what proves the right to the code never pass through the browser.
    let trade = world.stub.asked("/provider/token");
    let trade = trade.last().unwrap();
    for secret in [CLIENT_SECRET, &trade.field("code_verifier").unwrap()] {
        assert!(!asked.query.contains(secret));
    }
    assert!(!format!("{:?}", client.accounts().unwrap()).contains(CLIENT_SECRET));
}

#[test]
fn a_page_that_does_not_agree_links_nothing() {
    let (world, client) = with_a_page(json!({}));
    world.world().consent = Consent::Refuse;
    let look = |page: &str| assert!(browse(page).contains("did not work out"));
    let error = link_by_page(&client, look).unwrap_err();
    assert_eq!(
        (error.kind, &*error.code),
        (Kind::Denied, "sign_in_refused")
    );

    world.world().consent = Consent::Wait;
    let plan = LinkPlan::new(&client.accounts().unwrap(), &["mail".into()]).unwrap();
    let stop = Stop::default();
    let mut address = String::new();
    let mut show = |shown: &Prompt| {
        address = shown.page.raw().to_owned();
        stop.stop();
    };
    let error = client
        .link_group(&plan.sign_ins[0], &mut show, &stop)
        .unwrap_err();
    assert_eq!(error.kind, Kind::Stopped);
    // Nobody waits there any more.
    let host = address.trim_start_matches("http://").split('/').next();
    assert!(std::net::TcpStream::connect(host.unwrap()).is_err());
    assert!(world.stub.asked("/v1/accounts/mail").is_empty());
}

#[test]
fn a_code_that_the_provider_does_not_take_links_nothing() {
    let (world, client) = with_a_page(json!({"client_secret": "outdated"}));
    let look = |page: &str| assert!(browse(page).contains("go back to Turul"));
    let error = link_by_page(&client, look).unwrap_err();
    assert_eq!(error.code, "sign_in_refused");
    assert!(error.message.contains("invalid_client"), "{error}");
    assert!(world.stub.asked("/v1/accounts/mail").is_empty());

    // Somebody else's code does not fit to what this sign-in can prove.
    let (world, client) = with_a_page(json!({}));
    let error = link_by_page(&client, |page| {
        let asked = visit(page).location.unwrap();
        let (_, state) = asked.split_once("state=").unwrap();
        let state = state.split('&').next().unwrap();
        let (door, _) = page.rsplit_once('/').unwrap();
        browse(&format!("{door}/?code=theirs&state={state}"));
    })
    .unwrap_err();
    assert!(error.message.contains("invalid_grant"), "{error}");
    assert!(world.stub.asked("/v1/accounts/mail").is_empty());
}

#[test]
fn a_sign_in_that_makes_no_sense_is_refused_before_anybody_is_asked() {
    let device = "http://127.0.0.1:1/device";
    let cases = [
        (json!({"page_url": null}), "how to sign in"),
        (json!({"device_url": device}), "how to sign in"),
        (json!({"token_url": "http://login.example/token"}), "https"),
        (json!({"page_url": "http://login.example/page"}), "https"),
    ];
    let (world, client) = with_a_page(json!({}));
    let accounts = client.accounts().unwrap();
    let account = accounts.iter().find(|one| one.name == "mail").unwrap();
    for (change, reason) in cases {
        let mut sign_in = serde_json::to_value(account.sign_in.as_ref().unwrap()).unwrap();
        for (name, value) in change.as_object().unwrap() {
            sign_in[name] = value.clone();
        }
        let group = LinkGroup {
            sign_in: serde_json::from_value(sign_in).unwrap(),
            accounts: vec!["mail".into()],
        };
        let mut show = |_: &Prompt| panic!("nobody has to be asked");
        let error = client
            .link_group(&group, &mut show, &Stop::default())
            .unwrap_err();
        assert_eq!(error.kind, Kind::Protocol, "{error}");
        assert!(error.message.contains(reason), "{error}");
    }
    assert!(world.stub.asked("/provider/page").is_empty());
}

#[test]
fn an_account_that_cannot_be_linked_does_not_stop_the_others() {
    let world = Turul::start();
    let (client, _) = client(world.url(), None);
    agreeing(&client).unwrap();
    let denied = Answer::error(403, "upstream_denied", "not a member");
    world.world().answer("PUT /v1/accounts/code", denied);
    let plan = LinkPlan::new(&client.accounts().unwrap(), &[]).unwrap();
    let linked = client
        .link_group(&plan.sign_ins[0], &mut |_| {}, &Stop::default())
        .unwrap();
    let failed: Vec<_> = linked.iter().filter(|one| one.outcome.is_err()).collect();
    assert_eq!(failed.len(), 1);
    assert_eq!(failed[0].account, "code");
}

#[test]
fn account_names_cannot_change_the_address() {
    let world = Turul::start();
    let (client, _) = client(world.url(), None);
    agreeing(&client).unwrap();
    let before = world.stub.requests().len();
    let credential = Credential::Bearer {
        token: Secret::new("t"),
        refresh_token: None,
        expires_at: None,
    };
    for name in ["../reviews", "a/b", "a?b", "", "A"] {
        assert_eq!(client.unlink(name).unwrap_err().kind, Kind::Invalid);
        let error = client.link(name, &credential).unwrap_err();
        assert_eq!(error.kind, Kind::Invalid);
    }
    assert_eq!(world.stub.requests().len(), before);
}

// --- reviews ---------------------------------------------------------------------------

#[test]
fn a_review_is_submitted_followed_and_read() {
    let world = Turul::start();
    let (client, _) = client(world.url(), None);
    agreeing(&client).unwrap();
    let mut review = NewReview::new("backend", NewSelection::between("main", "topic"));
    review.tickets = vec!["SHOP-7".into()];
    review.pending = vec![NewPendingFile {
        path: "a b&c.cs".into(),
        text: None,
    }];
    let started = client.submit(&review, Some("my-key-1")).unwrap();
    let sent = &world.stub.asked("/v1/reviews")[0];
    assert_eq!(sent.header("idempotency-key"), Some("my-key-1"));
    assert_eq!(
        sent.json(),
        json!({"profile": "backend", "selection": {"base": "main", "head": "topic"},
            "tickets": ["SHOP-7"], "pending": [{"path": "a b&c.cs", "text": null}]})
    );
    let states = Mutex::new(Vec::new());
    let done = client
        .wait(started.id, None, &Stop::default(), &mut |review| {
            states.lock().unwrap().push(review.state);
        })
        .unwrap();
    assert_eq!(
        states.into_inner().unwrap(),
        [ReviewState::Running, ReviewState::Completed]
    );
    let result = done.result.unwrap();
    assert_eq!((result.findings.len(), result.signals.len()), (2, 1));

    client
        .diff(started.id, Some("orders"), Some("a b&c.cs"))
        .unwrap();
    let path = format!("/v1/reviews/{}/diff", started.id);
    let asked = &world.stub.asked(&path)[0];
    assert_eq!(asked.field("path").unwrap(), "a b&c.cs");
    client
        .graph(started.id, Some("http:GET /x"), Some(3))
        .unwrap();
    client.context(started.id).unwrap();
    client.usage(Some(started.id), 10).unwrap();
    assert_eq!(client.cancel(started.id).unwrap_err().kind, Kind::Conflict);
}

#[test]
fn waiting_survives_an_outage_and_ends_when_told_to() {
    let world = Turul::start();
    world.world().outcome = Outcome::Endless;
    let (client, _) = client(world.url(), None);
    agreeing(&client).unwrap();
    let review = NewReview::new("backend", NewSelection::change(1));
    let id = client.submit(&review, None).unwrap().id;

    let limit = Some(Duration::from_millis(700));
    let error = client
        .wait(id, limit, &Stop::default(), &mut |_| {})
        .unwrap_err();
    assert_eq!(error.code, "still_running");

    let stop = Stop::default();
    let stopped = stop.clone();
    let error = client
        .wait(id, None, &stop, &mut |_| stopped.stop())
        .unwrap_err();
    assert_eq!(error.kind, Kind::Stopped);

    let path = format!("GET /v1/reviews/{id}");
    world
        .world()
        .answer(&path, Answer::error(503, "unavailable", "starting"));
    std::thread::scope(|scope| {
        let waiting = scope.spawn(|| client.wait(id, None, &Stop::default(), &mut |_| {}));
        std::thread::sleep(Duration::from_millis(800));
        world.world().instead.clear();
        world.world().outcome = Outcome::Clean;
        let done = waiting.join().unwrap().unwrap();
        assert_eq!(done.state, ReviewState::Completed);
    });
}

#[test]
fn reviews_are_found_by_the_start_of_their_id() {
    let world = Turul::start();
    let (client, _) = client(world.url(), None);
    agreeing(&client).unwrap();
    let find = |text: &str| client.find(&ReviewName::parse(text).unwrap());
    assert_eq!(find("latest").unwrap().to_string(), FINISHED);
    assert_eq!(find(&FAILED[..8]).unwrap().to_string(), FAILED);
    assert_eq!(find("ffff").unwrap_err().kind, Kind::NotFound);
    let review = NewReview::new("backend", NewSelection::change(1));
    client.submit(&review, None).unwrap();
    client.submit(&review, None).unwrap();
    assert_eq!(find("0000").unwrap_err().kind, Kind::Invalid);
}

// --- questions -------------------------------------------------------------------------

#[test]
fn a_question_is_asked_followed_and_read() {
    let world = Turul::start();
    let (client, _) = client(world.url(), None);
    agreeing(&client).unwrap();
    let stop = Stop::default();
    let mut question = NewQuestion::new("backend", "Who may cancel?\nAnd why?");
    question.follows = Some(ANSWERED.parse().unwrap());
    let mut rows = NewLookup::new(Tool::Rows);
    rows.table = "requests".into();
    rows.filters = vec![NewCondition {
        field: "Status".into(),
        op: Operator::Over,
        value: "499".into(),
    }];
    question.lookups = vec![NewLookup::open("SHOP-12"), rows];
    let asked = client.ask(&question, Some("my-key-1")).unwrap();
    assert_eq!(asked.conversation.to_string(), ANSWERED);
    let sent = &world.stub.asked("/v1/questions")[0];
    assert_eq!(sent.header("idempotency-key"), Some("my-key-1"));
    assert_eq!(
        sent.json(),
        json!({"profile": "backend", "question": "Who may cancel?\nAnd why?",
            "follows": ANSWERED, "lookups": [
                {"tool": "open", "reference": "SHOP-12"},
                {"tool": "rows", "table": "requests",
                 "filters": [{"field": "Status", "op": "over", "value": "499"}]}]})
    );

    let states = Mutex::new(Vec::new());
    let done = client
        .wait_for_answer(asked.id, None, &stop, &mut |question| {
            let progress = question.progress.line().contains("order cancel");
            states.lock().unwrap().push((question.state, progress));
        })
        .unwrap();
    assert_eq!(
        states.into_inner().unwrap(),
        [
            (ReviewState::Running, true),
            (ReviewState::Completed, false)
        ]
    );
    let answer = done.answer.unwrap();
    assert_eq!((answer.statements.len(), answer.citations.len()), (3, 3));

    let shown = client.shown(asked.id).unwrap().shown;
    assert_eq!(shown.len(), 3);
    assert_eq!(client.sent(asked.id, 2).unwrap().steps, 2);
    assert_eq!(client.sent(asked.id, 3).unwrap_err().kind, Kind::NotFound);
    let names = client.names(asked.id, &stop).unwrap().names;
    assert_eq!(names.len(), 2);
    let ticket = client.open_evidence(asked.id, "e1", &stop).unwrap();
    // What is shown to people has the names that the model never saw.
    assert!(ticket.items[0].text.line().contains("Ilona Varga"));
    assert!(shown[0].text.line().starts_with("<person:1>"));
    let again = client.look("backend", &NewLookup::from(&ticket.items[0].open), &stop);
    assert_eq!(again.unwrap(), ticket);
    client.usage(Some(asked.id), 10).unwrap();
    let late = client.cancel_question(asked.id).unwrap_err();
    assert_eq!(late.kind, Kind::Conflict);
}

#[test]
fn a_question_without_an_answer_says_why() {
    let world = Turul::start();
    let (client, _) = client(world.url(), None);
    agreeing(&client).unwrap();
    let stop = Stop::default();
    let ask = |outcome: Outcome| {
        world.world().outcome = outcome;
        let question = NewQuestion::new("backend", "Why?");
        client.ask(&question, None).unwrap().id
    };
    let nothing = ask(Outcome::Clean);
    let nothing = client.wait_for_answer(nothing, None, &stop, &mut |_| {});
    let answer = nothing.unwrap().answer.unwrap();
    assert!(answer.statements.is_empty() && !answer.missing.is_empty());

    let failed = ask(Outcome::Failure);
    let failed = client.wait_for_answer(failed, None, &stop, &mut |_| {});
    let failed = failed.unwrap();
    assert!(failed.answer.is_none() && failed.failure.is_some());
    assert_eq!(client.shown(failed.id).unwrap_err().code, "no_result");

    let endless = ask(Outcome::Endless);
    let mut next = NewQuestion::new("backend", "And why?");
    next.follows = Some(endless);
    let early = client.ask(&next, None).unwrap_err();
    assert_eq!((early.kind, &*early.code), (Kind::Conflict, "not_answered"));
    let limit = Some(Duration::from_millis(100));
    let error = client.wait_for_answer(endless, limit, &stop, &mut |_| {});
    assert_eq!(error.unwrap_err().code, "still_running");
    client.cancel_question(endless).unwrap();
    let stopped = client.wait_for_answer(endless, None, &stop, &mut |_| {});
    assert_eq!(stopped.unwrap().state, ReviewState::Cancelled);
}

#[test]
fn questions_are_listed_by_page_and_by_conversation() {
    let world = Turul::start();
    let (client, _) = client(world.url(), None);
    agreeing(&client).unwrap();
    let ids = |page: &turul_sdk::models::QuestionPage| {
        let ids = page.questions.iter().map(|question| question.id);
        ids.map(|id| id.to_string()).collect::<Vec<_>>()
    };
    let first = client.questions(2, None, None).unwrap();
    assert_eq!(ids(&first), [FOLLOWED, ANSWERED]);
    let next = first.next.unwrap();
    let last = client.questions(2, Some(next.raw()), None).unwrap();
    assert_eq!(ids(&last), [UNANSWERED, HIDDEN]);
    assert!(last.next.is_none() && last.questions[1].withheld);
    let conversation = client.questions(20, None, Some(ANSWERED.parse().unwrap()));
    assert_eq!(ids(&conversation.unwrap()), [FOLLOWED, ANSWERED]);

    let find = |text: &str| client.find_question(&ReviewName::parse(text).unwrap());
    assert_eq!(find("latest").unwrap().to_string(), FOLLOWED);
    assert_eq!(find(&HIDDEN[..8]).unwrap().to_string(), HIDDEN);
    let missing = find("ffff").unwrap_err();
    assert_eq!(missing.kind, Kind::NotFound);
    assert!(missing.message.contains("no question"), "{missing}");
}

#[test]
fn a_lookup_waits_while_the_server_still_reads() {
    let world = Turul::start();
    let (client, _) = client(world.url(), None);
    agreeing(&client).unwrap();
    let lookup = NewLookup::search("orders");
    for (status, code) in [
        (503, "still_reading"),
        (409, "too_many_lookups"),
        (503, "busy"),
    ] {
        let before = world.stub.asked("/v1/lookups").len();
        let wait = Answer::error(status, code, "ask again in a moment");
        world.world().answer("POST /v1/lookups", wait);
        std::thread::scope(|scope| {
            let looking = scope.spawn(|| client.look("backend", &lookup, &Stop::default()));
            std::thread::sleep(Duration::from_millis(700));
            world.world().instead.clear();
            assert_eq!(looking.join().unwrap().unwrap().items.len(), 2);
        });
        assert!(
            world.stub.asked("/v1/lookups").len() >= before + 2,
            "{code}"
        );
    }

    let wait = Answer::error(503, "still_reading", "ask again in a moment");
    world
        .world()
        .answer("GET /v1/profiles/backend/sources", wait);
    let stop = Stop::default();
    std::thread::scope(|scope| {
        let looking = scope.spawn(|| client.sources("backend", &stop));
        std::thread::sleep(Duration::from_millis(100));
        stop.stop();
        assert_eq!(looking.join().unwrap().unwrap_err().kind, Kind::Stopped);
    });

    // Nothing else gets better by asking again.
    let broken = Answer::error(503, "unavailable", "the database is down");
    world.world().answer("POST /v1/lookups", broken);
    let before = world.stub.asked("/v1/lookups").len();
    let error = client
        .look("backend", &lookup, &Stop::default())
        .unwrap_err();
    assert_eq!(error.code, "unavailable");
    assert_eq!(world.stub.asked("/v1/lookups").len(), before + 1);
}

#[test]
fn a_coding_agent_reads_what_the_server_prepared_for_it() {
    let world = Turul::start();
    let (client, _) = client(world.url(), None);
    agreeing(&client).unwrap();
    let stop = Stop::default();
    let agent = AgentSession {
        profile: "backend".into(),
        id: FINISHED.parse().unwrap(),
        most: Some(9000),
    };
    let context = client.task_context(&agent, "SHOP-12", &stop).unwrap();
    assert!(context.fresh && context.more);
    assert_eq!((context.evidence.len(), context.left_out.len()), (2, 1));
    assert_eq!(context.omitted, 2);
    let sent = &world.stub.asked("/v1/agents/context")[0];
    assert_eq!(
        sent.json(),
        json!({"profile": "backend", "session": FINISHED, "most": 9000, "task": "SHOP-12"})
    );

    let id = context.evidence[0].id.raw();
    let found = client.look_for_agent(&agent, &NewLookup::open(id), &[], &stop);
    let found = found.unwrap();
    assert_eq!(found.evidence, context.evidence[..1]);
    assert!(!found.fresh);
    let sent = &world.stub.asked("/v1/agents/lookups")[0];
    assert_eq!(
        sent.json(),
        json!({"profile": "backend", "session": FINISHED, "most": 9000,
            "lookup": {"tool": "open", "reference": "e1"}})
    );
    let nothing = client.look_for_agent(&agent, &NewLookup::open("SHOP-1"), &[], &stop);
    let nothing = nothing.unwrap();
    assert!(nothing.evidence.is_empty() && !nothing.gaps.is_empty());

    let sources = client.agent_sources(&agent, &stop).unwrap();
    assert_eq!(sources.sources.len(), 3);
    let sent = &world.stub.asked("/v1/agents/sources")[0];
    assert_eq!(sent.field("session").unwrap(), FINISHED);
}

#[test]
fn a_coding_agent_waits_like_everybody_else_and_asks_nothing_impossible() {
    let world = Turul::start();
    let (client, _) = client(world.url(), None);
    agreeing(&client).unwrap();
    let stop = Stop::default();
    let mut agent = AgentSession {
        profile: "backend".into(),
        id: FINISHED.parse().unwrap(),
        most: None,
    };
    let wait = Answer::error(503, "still_reading", "ask again in a moment");
    world.world().answer("POST /v1/agents/context", wait);
    std::thread::scope(|scope| {
        let reading = scope.spawn(|| client.task_context(&agent, "SHOP-12", &stop));
        std::thread::sleep(Duration::from_millis(700));
        world.world().instead.clear();
        assert_eq!(reading.join().unwrap().unwrap().evidence.len(), 2);
    });

    let before = world.stub.requests().len();
    let long = "a".repeat(MAX_TASK + 1);
    for task in ["", " \n", "a\0b", &long] {
        let error = client.task_context(&agent, task, &stop).unwrap_err();
        assert_eq!(error.kind, Kind::Invalid, "{task:?}");
    }
    let lookup = NewLookup::search("orders");
    for (profile, most) in [
        ("../me", None),
        ("backend", Some(MIN_ROOM - 1)),
        ("backend", Some(MAX_ROOM + 1)),
    ] {
        agent.profile = profile.into();
        agent.most = most;
        let errors = [
            client.task_context(&agent, "SHOP-12", &stop).unwrap_err(),
            client
                .look_for_agent(&agent, &lookup, &[], &stop)
                .unwrap_err(),
            client.agent_sources(&agent, &stop).unwrap_err(),
        ];
        assert!(errors.iter().all(|error| error.kind == Kind::Invalid));
    }
    assert_eq!(world.stub.requests().len(), before);
}

#[test]
fn names_in_an_answer_cannot_change_the_address() {
    let world = Turul::start();
    let (client, _) = client(world.url(), None);
    agreeing(&client).unwrap();
    let (id, stop) = (ANSWERED.parse().unwrap(), Stop::default());
    let before = world.stub.requests().len();
    for evidence in ["", "e0", "e1/../../me", "e1?x=1", "1", "e123456", "names"] {
        let error = client.open_evidence(id, evidence, &stop).unwrap_err();
        assert_eq!(error.kind, Kind::Invalid, "{evidence}");
    }
    let lookup = NewLookup::search("orders");
    for profile in ["../me", "a/b", "", "A"] {
        let error = client.sources(profile, &stop).unwrap_err();
        assert_eq!(error.kind, Kind::Invalid);
        let error = client.look(profile, &lookup, &stop).unwrap_err();
        assert_eq!(error.kind, Kind::Invalid);
        let question = NewQuestion::new(profile, "Why?");
        assert_eq!(client.ask(&question, None).unwrap_err().kind, Kind::Invalid);
    }
    assert_eq!(world.stub.requests().len(), before);
}

#[test]
fn text_from_the_server_is_harmless_everywhere() {
    let world = Turul::start();
    let (client, _) = client(world.url(), None);
    agreeing(&client).unwrap();
    let id = FINISHED.parse().unwrap();
    let (question, stop) = (ANSWERED.parse().unwrap(), Stop::default());
    let lookup = NewLookup::search("orders");
    let agent = AgentSession {
        profile: "backend".into(),
        id,
        most: None,
    };
    let everything = [
        serde_json::to_string_pretty(&client.task_context(&agent, "SHOP-12", &stop).unwrap())
            .unwrap(),
        serde_json::to_string_pretty(&client.agent_sources(&agent, &stop).unwrap()).unwrap(),
        serde_json::to_string_pretty(&client.reviews(100, None).unwrap()).unwrap(),
        serde_json::to_string_pretty(&client.review(id).unwrap()).unwrap(),
        serde_json::to_string_pretty(&client.context(id).unwrap()).unwrap(),
        serde_json::to_string_pretty(&client.diff(id, None, None).unwrap()).unwrap(),
        serde_json::to_string_pretty(&client.questions(100, None, None).unwrap()).unwrap(),
        serde_json::to_string_pretty(&client.question(question).unwrap()).unwrap(),
        serde_json::to_string_pretty(&client.shown(question).unwrap()).unwrap(),
        serde_json::to_string_pretty(&client.sent(question, 1).unwrap()).unwrap(),
        serde_json::to_string_pretty(&client.names(question, &stop).unwrap()).unwrap(),
        serde_json::to_string_pretty(&client.sources("backend", &stop).unwrap()).unwrap(),
        serde_json::to_string_pretty(&client.look("backend", &lookup, &stop).unwrap()).unwrap(),
    ];
    for text in everything {
        assert!(text.contains("evil"), "the hostile text was there");
        harmless(&text);
    }
}

fn me() -> serde_json::Value {
    json!({"subject": "alice", "method": "oidc", "workspace": "shop",
        "workspace_revision": "1", "profiles": []})
}

fn queued() -> serde_json::Value {
    json!({"id": FINISHED, "profile": "backend", "title": "", "state": "queued",
        "created_at": "2026-03-04T05:06:07Z", "workspace_revision": "r1",
        "request": {"profile": "backend", "selection": {"change": 1}}})
}
